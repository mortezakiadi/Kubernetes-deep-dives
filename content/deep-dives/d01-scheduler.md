---
id: d-scheduler
title: "How kube-scheduler picks a node"
short: "Kubernetes Scheduler"
summary: "Why a pod stays Pending, how nodes get points, and why a soft rule can lose."
---
Every new pod goes through the same decision. First the scheduler **chooses** a node in two phases. It *filters* out the nodes that can't run the pod, and then it *scores* the ones that are left. After that it **binds** the pod to the winner. Binding is a separate last step that only records the choice. This page walks through that decision one step at a time.

### Phase 1: filtering

A developer deploys a new service, but the pod never starts. It stays in `Pending`, and `kubectl describe pod` says `0/12 nodes are available`. The developer is confused. The monitoring dashboard shows every node at about 35% CPU, so there seems to be lots of room. Why won't Kubernetes place the pod? And how do you find the rule that is blocking it?

![Phase 1: filtering](diagrams/sections/d01-1.svg)

The scheduler picks a node in two phases, **filtering** and then **scoring**, and then it binds the pod to the node it chose. This picture shows the first phase. Here the scheduler looks for every node that is physically and logically able to host the pod. Each node goes through a row of checks. These checks are called filter plugins (an older name for them is "predicates"). If a node fails even one check, it is out.

- The box labelled "EKS Scheduler" is the Kubernetes scheduler. It is the "brain" that decides where every new pod lives.
- Phase 1 is filtering, also called the "predicate" phase. It has one job: keep only the nodes that can run the pod.

The checks below are the common reasons a node gets filtered out.

#### Insufficient resources: the fit check

This check explains the developer's problem. The scheduler counts what pods **request**. It does not look at what they actually **use**. The dashboard, on the other hand, shows real usage. So a node can be 35% busy and still be fully booked on paper.

Here is how the check works. The scheduler starts with the node's **allocatable** CPU and memory. That is the node's capacity minus what is held back for the kubelet, the operating system and the eviction buffer. It subtracts the *requests* of the pods already on the node. Then it checks that what is left is at least as big as the new pod's request. The answer is just yes or no. This step is not bin-packing. In other words, it only asks whether the pod fits on a node. Picking the best of the nodes that fit happens later.

A worked example with one node:

- The node has 4 CPU cores of capacity and about **3.9 allocatable**.
- Three pods already run there. Pod A requests 1.5 cores and uses 0.3. Pod B requests 1.5 and uses 0.5. Pod C requests 0.8 and uses 0.6.
- Together they reserve **3.8 cores** but use only **1.4**. That is about 35% of the node, and the dashboard shows that 35%.
- The new pod requests 0.5 cores. The scheduler works out 3.9 − 3.8 = **0.1 cores left**. That is less than 0.5, so the node fails the filter, even though about 2.5 cores sit idle.

Here are the same numbers side by side:

<table class="mini"><thead><tr><th>CPU cores</th><th>Scheduler's view (requests)</th><th>Dashboard's view (real usage)</th></tr></thead><tbody><tr><td>Pod A</td><td>1.5</td><td>0.3</td></tr><tr><td>Pod B</td><td>1.5</td><td>0.5</td></tr><tr><td>Pod C</td><td>0.8</td><td>0.6</td></tr><tr class="sum"><td>Total on the node</td><td>3.8 of 3.9 allocatable</td><td>1.4 (about 35%)</td></tr><tr class="sum"><td>Room left</td><td>0.1</td><td>about 2.5</td></tr><tr class="verdict"><td>New pod needs 0.5</td><td class="no">✗ doesn't fit: node filtered out</td><td class="yes">✓ would easily fit</td></tr></tbody></table>

All 12 nodes look like this one. The result is `0/12 nodes are available: 12 Insufficient cpu`, which is exactly the message the developer saw.

Why does Kubernetes work this way? A request is a promise. If pod A suddenly needs its full 1.5 cores, it must be able to get them. So the scheduler can't give that reserved space to another pod just because it happens to be idle right now. The usual fix is to make the requests match real usage, rather than adding nodes. Tools like Goldilocks or the Vertical Pod Autoscaler help with that.

The part of the scheduler that runs this check is a plugin called **NodeResourcesFit**. The scheduler is built from many internal modules like this, for both filtering and scoring. NodeResourcesFit is built into kube-scheduler and switched on by default, so there is nothing to install or enable.

Your pod only supplies the `requests`. You never name the plugin. The plugin's own settings live in the scheduler's configuration. [The YAML just below](#fit-check-yaml) shows both: first your pod, and then the scheduler's configuration with its default values.

You normally don't write that configuration. The `KubeSchedulerConfiguration` in the second half of the YAML is only there to show the hidden defaults. They already apply without it. You would write one only to change them, and on managed control planes like EKS you can't change the default scheduler at all.

Passing the check is a plain yes. A nearly full node with just enough room passes just as well as an almost empty node. Choosing between them happens later, in scoring. There the default (LeastAllocated) spreads pods out, and bin-packing (MostAllocated) has to be turned on on purpose. See [Phase 2: scoring plugins](#d01-3).

<div id="fit-check-yaml" class="anchor"></div>

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: api
spec:
  containers:
  - name: api
    image: my-company/api:1.4
    resources:
      requests:          # the scheduler adds up requests, not real usage #!
        cpu: "500m" #!
        memory: "1Gi" #!
---
# kube-scheduler's own config file, passed with --config. NOT applied with kubectl.
# Without it, the scheduler uses these same built-in defaults.
apiVersion: kubescheduler.config.k8s.io/v1
kind: KubeSchedulerConfiguration
profiles:
- schedulerName: default-scheduler
  pluginConfig:
  - name: NodeResourcesFit     # filter: does the pod fit? + score: which node is best? #!
    args:
      scoringStrategy:
        type: LeastAllocated   # the default (spread); MostAllocated = bin-pack #!
        resources:
        - name: cpu
          weight: 1
        - name: memory
          weight: 1
```

#### When would you write a KubeSchedulerConfiguration?

Only when you want to *change* the scheduler's built-in settings. There are two things to know first.

It isn't a Kubernetes object. It has an `apiVersion` and a `kind`, but you don't `kubectl apply` it, and the API would reject it if you tried. It is a config file that the kube-scheduler program reads when it starts. You pass it with `--config`.

Where you can use it depends on who runs the scheduler:

- **Self-managed clusters** (for example kubeadm). You point the scheduler's static pod at your own file. For example, you can switch to MostAllocated bin-packing or change plugin weights.
- **Managed clusters** (EKS, GKE, AKS). The provider runs the default scheduler, so you can't change its file. EKS does expose one scoring setting, spread or pack by resource use, which is covered under LeastAllocated below. For anything else, you run a second scheduler as a normal Deployment. It gets its own `KubeSchedulerConfiguration` from a ConfigMap, and you point specific pods at it with `schedulerName`. Volcano and KAI work the same way, as replacement schedulers.

For the full list of built-in plugins, and what changes once a second scheduler shares the cluster, see [Built-in plugins, and what a second scheduler changes](#d01-9) in the Kubernetes Multi-Scheduler deep dive.

#### Node selector mismatch

If the pod has a `nodeSelector`, for example `disktype: ssd`, then every node without that exact label is dropped.

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: api
spec:
  nodeSelector: #!
    disktype: ssd        # only nodes labelled disktype=ssd pass the filter #!
  containers:
  - name: api
    image: my-company/api:1.4
```

#### Taints and tolerations: the "keep out" sign

A taint lets a node push pods away. Only pods with a matching toleration stay on the list. The taint is set on the **node** and the toleration on the **pod**. The YAML below shows both.

```yaml
# 1. The taint lives on the NODE. You add it with a command:
#      kubectl taint nodes gpu-node-1 dedicated=gpu:NoSchedule #!
#    (or in the node group / Karpenter NodePool config). The node then looks like this:
apiVersion: v1
kind: Node
metadata:
  name: gpu-node-1
spec:
  taints: #!
  - key: dedicated #!
    value: gpu #!
    effect: NoSchedule        # pods without a matching toleration are filtered out #!
---
# 2. The toleration lives on the POD that is allowed in
apiVersion: v1
kind: Pod
metadata:
  name: trainer
spec:
  tolerations: #!
  - key: dedicated #!
    operator: Equal
    value: gpu #!
    effect: NoSchedule #!
  containers:
  - name: trainer
    image: my-company/trainer:2.0
```

#### Affinity and anti-affinity rules

A *required* node affinity, such as "must run in us-east-1a", removes every node that breaks the rule. So does a required pod anti-affinity, such as "never on a node that already runs a copy of me".

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: api-1
  labels:
    app: api
spec:
  affinity:
    nodeAffinity:
      requiredDuringSchedulingIgnoredDuringExecution: #!
        nodeSelectorTerms:
        - matchExpressions:
          - key: topology.kubernetes.io/zone
            operator: In
            values: ["us-east-1a"] #!
    podAntiAffinity:
      requiredDuringSchedulingIgnoredDuringExecution: #!
      - labelSelector:
          matchLabels:
            app: api
        topologyKey: kubernetes.io/hostname   # never two api pods on one node #!
  containers:
  - name: api
    image: my-company/api:1.4
```

#### Can one pod use all of these rules together?

Yes. One pod can use taints, tolerations, affinity and anti-affinity at the same time, and the order you write them in doesn't matter.

They are separate fields. `tolerations`, `nodeSelector`, `affinity.nodeAffinity`, `affinity.podAffinity`, `affinity.podAntiAffinity` and `topologySpreadConstraints` are all named fields of the pod spec, so you can write them in any order.

Every hard rule must pass. The scheduler runs its filters in its own fixed order, and a node survives only if it passes *all* of them. That is a logical AND, and an AND gives the same answer in any order.

Inside node affinity there are two kinds of grouping. Several `nodeSelectorTerms` are joined with **OR**, so matching any one term is enough. Several `matchExpressions` inside one term are joined with **AND**, so the node must match all of them.

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: report-builder
spec:
  affinity:
    nodeAffinity:
      requiredDuringSchedulingIgnoredDuringExecution:
        nodeSelectorTerms:          # term 1 OR term 2
        - matchExpressions:         # term 1: zone a AND an SSD  #!
          - key: topology.kubernetes.io/zone
            operator: In
            values: ["us-east-1a"]
          - key: disktype
            operator: In
            values: ["ssd"]
        - matchExpressions:         # term 2: OR any m6i node  #!
          - key: node.kubernetes.io/instance-type
            operator: In
            values: ["m6i.2xlarge", "m6i.4xlarge"]
  containers:
  - name: builder
    image: my-company/report-builder:3.1
```

Preferred (soft) rules work differently. They are wishes that come with points. Each node earns the `weight` of every preferred rule it matches, and the node with the most points is favoured. The order of the rules doesn't make one more important. In the example below, a node in zone a earns 90 points, an SSD node earns 10, a node with both earns 100, and a node with neither earns 0. If you swap the two rules in the YAML, you get exactly the same result. These points then become NodeAffinity's score, which is added to the scores of the other plugins.

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: report-builder
spec:
  affinity:
    nodeAffinity:
      preferredDuringSchedulingIgnoredDuringExecution:
      - weight: 10                  # listed first, but counts little  #!
        preference:
          matchExpressions:
          - key: disktype
            operator: In
            values: ["ssd"]
      - weight: 90                  # listed second, but counts most  #!
        preference:
          matchExpressions:
          - key: topology.kubernetes.io/zone
            operator: In
            values: ["us-east-1a"]
  containers:
  - name: builder
    image: my-company/report-builder:3.1
```

What if these rules were *required* instead? Then the story changes. Required rules are pass/fail filters. They don't give scores. There is no `weight` or `preference`. A node either passes or is removed, and if no node passes, the pod stays `Pending`. It does not run somewhere less ideal.

With required rules you also have to choose between AND and OR. A required rule lists its conditions under `nodeSelectorTerms`, and the way you group them sets the logic. Conditions inside the *same* term must all match (AND). Separate terms are alternatives, and matching any one of them is enough (OR). So you have to decide whether you mean "SSD **and** zone a" or "SSD **or** zone a":

```yaml
# Both conditions in ONE term → AND: an SSD node that is also in us-east-1a
apiVersion: v1
kind: Pod
metadata:
  name: report-builder
spec:
  affinity:
    nodeAffinity:
      requiredDuringSchedulingIgnoredDuringExecution:   # no weights allowed  #!
        nodeSelectorTerms:
        - matchExpressions:          # one term, two conditions = AND  #!
          - key: disktype
            operator: In
            values: ["ssd"]
          - key: topology.kubernetes.io/zone
            operator: In
            values: ["us-east-1a"]
  containers:
  - name: builder
    image: my-company/report-builder:3.1
---
# Each condition in its OWN term → OR: an SSD node anywhere, or any node in us-east-1a
apiVersion: v1
kind: Pod
metadata:
  name: report-builder
spec:
  affinity:
    nodeAffinity:
      requiredDuringSchedulingIgnoredDuringExecution:
        nodeSelectorTerms:
        - matchExpressions:          # term 1  #!
          - key: disktype
            operator: In
            values: ["ssd"]
        - matchExpressions:          # term 2 (OR)  #!
          - key: topology.kubernetes.io/zone
            operator: In
            values: ["us-east-1a"]
  containers:
  - name: builder
    image: my-company/report-builder:3.1
```

This table shows how the three versions treat each kind of node:

<table class="mini"><thead><tr><th>Node</th><th>Preferred (10 / 90)</th><th>Required, AND</th><th>Required, OR</th></tr></thead><tbody><tr><td>SSD, in zone a</td><td>best choice</td><td class="yes">✓ allowed</td><td class="yes">✓ allowed</td></tr><tr><td>Zone a, no SSD</td><td>strong choice (90)</td><td class="no">✗ removed</td><td class="yes">✓ allowed</td></tr><tr><td>SSD, other zone</td><td>weak choice (10)</td><td class="no">✗ removed</td><td class="yes">✓ allowed</td></tr><tr><td>Neither</td><td>allowed, lowest score</td><td class="no">✗ removed</td><td class="no">✗ removed</td></tr><tr class="sum"><td>No matching node at all</td><td>pod runs anyway</td><td>pod stays Pending</td><td>pod stays Pending</td></tr></tbody></table>

In all three versions the order still doesn't matter. And `IgnoredDuringExecution` still means a running pod isn't moved if labels change later. A common pattern is to mix them. Use a required rule for what you can't give up, such as the zone where the data lives. Then add a preferred rule for nice-to-haves, such as an SSD with weight 50.

#### Why taints, tolerations and affinity usually go together

A toleration only *allows* a pod onto a tainted node. It doesn't *send* the pod there, so the pod could still land on any untainted node. That is why dedicated nodes use three pieces:

1. a **taint** on the nodes, which keeps other pods off,
2. a **toleration** on the pod, which lets it in,
3. **node affinity** or a `nodeSelector` on the pod, which sends it there.

Teams often add pod anti-affinity as well, to spread the replicas across those nodes.

```yaml
# Toleration only: ALLOWED onto GPU nodes, but nothing sends it there.
# The scheduler may still pick any ordinary node.
apiVersion: v1
kind: Pod
metadata:
  name: trainer-loose
spec:
  tolerations:                       # lets it in  #!
  - key: dedicated
    value: gpu
    effect: NoSchedule
  containers:
  - name: trainer
    image: my-company/trainer:2.0
---
# Toleration + nodeSelector: allowed in AND sent there.
apiVersion: v1
kind: Pod
metadata:
  name: trainer-pinned
spec:
  tolerations:                       # lets it in  #!
  - key: dedicated
    value: gpu
    effect: NoSchedule
  nodeSelector:                      # sends it there  #!
    node-type: gpu                   #!
  containers:
  - name: trainer
    image: my-company/trainer:2.0
```

The full version, with node affinity and pod anti-affinity to spread replicas, is the ["dedicated GPU nodes" example](#dedicated-gpu-yaml) further down.

#### The long affinity names, decoded

Each name has two halves. The first half is about *scheduling* and the second half is about *running*.

- `requiredDuringScheduling…` is a **hard rule**. It is checked in the **filter phase**. If no node matches, the pod stays `Pending`.
- `preferredDuringScheduling…` is a **soft rule**. It is checked in the **scoring phase**, with a `weight` from 1 to 100. The pod still runs if nothing matches.
- `…IgnoredDuringExecution` means the rule is checked only when the pod is placed. If a node's labels, or the pods around it, change later, the running pod is **not** moved.
- `requiredDuringSchedulingRequiredDuringExecution` is described in the Kubernetes docs as a possible future version. It would evict running pods when the rule stops matching. It has never been built, so **affinity rules are never checked again once a pod is running**.

Both versions, `required…` and `preferred…`, exist for all three kinds of affinity. In the table, "both" means you can write either version.

<table class="mini"><thead><tr><th>Kind</th><th>What it controls</th><th>Versions</th><th>Needs <code>topologyKey</code>?</th></tr></thead><tbody><tr><td><code>nodeAffinity</code></td><td>which <b>nodes</b> to run on, by node label</td><td>both</td><td>no</td></tr><tr><td><code>podAffinity</code></td><td>run <b>near</b> certain other pods</td><td>both</td><td>yes</td></tr><tr><td><code>podAntiAffinity</code></td><td>run <b>away from</b> certain other pods</td><td>both</td><td>yes</td></tr></tbody></table>

#### What topologyKey does

"Run near" or "run away from" another pod raises a question: how close is near? The same node? The same zone? `topologyKey` answers that. You give it the name of a node label. The scheduler then treats two nodes as the *same place* when they have the same value for that label.

Here is an example. A pod with the anti-affinity rule "stay away from `app: api` pods" is being placed, and an `api` pod already runs on node A.

<table class="mini"><thead><tr><th>Node</th><th>hostname label</th><th>zone label</th><th>topologyKey: hostname</th><th>topologyKey: zone</th></tr></thead><tbody><tr><td>A (already runs an <code>api</code> pod)</td><td><code>node-a</code></td><td><code>us-east-1a</code></td><td>together</td><td>together</td></tr><tr><td>B</td><td><code>node-b</code></td><td><code>us-east-1a</code></td><td class="yes">apart: allowed</td><td class="no">together: avoided</td></tr><tr><td>C</td><td><code>node-c</code></td><td><code>us-east-1b</code></td><td class="yes">apart: allowed</td><td class="yes">apart: allowed</td></tr></tbody></table>

With `topologyKey: kubernetes.io/hostname`, every node has its own value, so only node A counts as "the same place". Node B is fine, even though it is in the same zone.

With `topologyKey: topology.kubernetes.io/zone`, nodes A and B both say `us-east-1a`, so they count as the same place. The pod avoids both of them and goes to node C in another zone.

So the same anti-affinity rule spreads pods across **nodes** or across **zones**. The only thing that changes is the label you name.

#### Moving a pod when things change: NoExecute taints

Affinity can't move a running pod, but two other features can. The first is a taint with `effect: NoExecute`.

Taints are a separate feature, and they are set on the *node*. Their `effect` decides how strict they are:

- `NoSchedule` is a hard rule for new pods.
- `PreferNoSchedule` is soft and only affects scoring.
- `NoExecute` also evicts pods that are *already running* on the node without a matching toleration. `tolerationSeconds` lets a pod stay for a set time first.

So the `NoExecute` effect behaves like the "during execution" half that affinity never got.

```yaml
# The NODE carries the taints (here one of each effect, to compare them)
apiVersion: v1
kind: Node
metadata:
  name: gpu-node-1
spec:
  taints:
  - key: dedicated
    value: gpu
    effect: NoSchedule           # new pods without a toleration: not scheduled here  #!
  - key: spot
    value: "true"
    effect: PreferNoSchedule     # new pods: avoided if possible (scoring only)  #!
  - key: maintenance
    value: "true"
    effect: NoExecute            # running pods without a toleration: evicted NOW  #!
---
# The POD tolerates all three; for NoExecute it may stay 10 minutes, then is evicted
apiVersion: v1
kind: Pod
metadata:
  name: inference
spec:
  tolerations:
  - key: dedicated
    operator: Equal
    value: gpu
    effect: NoSchedule
  - key: spot
    operator: Exists
    effect: PreferNoSchedule
  - key: maintenance
    operator: Exists
    effect: NoExecute
    tolerationSeconds: 600       # stay up to 10 min after the taint appears, then leave  #!
  containers:
  - name: server
    image: vllm/vllm-openai:latest
```

You can add the `NoExecute` taint to a running node with `kubectl taint nodes gpu-node-1 maintenance=true:NoExecute`. Pods *without* that toleration are evicted at once, and this pod is evicted after 600 seconds. Without `tolerationSeconds`, a pod with the toleration would stay forever.

<table class="mini"><thead><tr><th>The running pod has…</th><th>When the <code>NoExecute</code> taint is added</th></tr></thead><tbody><tr><td>no matching toleration</td><td class="no">evicted right away</td></tr><tr><td>a matching toleration with <code>tolerationSeconds: 600</code></td><td>stays 600 seconds, then evicted (unless the taint is removed first)</td></tr><tr><td>a matching toleration without <code>tolerationSeconds</code></td><td class="yes">never evicted by this taint</td></tr></tbody></table>

#### Doesn't a toleration defeat NoExecute?

Yes, if the person who writes the pod wants it to. A toleration is an opt-out, and the pod's author controls it. A toleration for `maintenance` with no `tolerationSeconds` means this taint never evicts that pod. Even worse, a toleration with **no key** and `operator: Exists` matches **every** taint:

```yaml
tolerations:
- operator: Exists      # no key, no effect: tolerates ALL taints, forever  #!
```

This is on purpose. Taints and tolerations are a tool for *placement*. They were never meant as a *security* tool. Some pods really must stay put. Node agents that run as DaemonSets, such as the CNI, log shippers and the GPU device plugin, get tolerations with no time limit from Kubernetes itself. If you need to enforce a rule, put the control somewhere the pod's author can't change it. There are three ways to do that.

**1. An admission policy that rejects such pods.** You can use the built-in `ValidatingAdmissionPolicy` (stable since Kubernetes 1.30), Kyverno or OPA Gatekeeper. The policy below rejects any pod outside `kube-system` that tolerates the `maintenance` taint, or every taint, without a time limit:

```yaml
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicy
metadata:
  name: noexecute-needs-time-limit
spec:
  failurePolicy: Fail
  matchConstraints:
    resourceRules:
    - apiGroups: [""]
      apiVersions: ["v1"]
      operations: ["CREATE", "UPDATE"]
      resources: ["pods"]
  validations:
  - expression: >-                     #!
      !has(object.spec.tolerations) ||
      object.spec.tolerations.all(t,
        has(t.tolerationSeconds) ||
        !((!has(t.effect) || t.effect == 'NoExecute') &&
          (!has(t.key) || t.key == '' || t.key == 'maintenance')))
    message: "Tolerations for the maintenance NoExecute taint (or for all taints) must set tolerationSeconds."
---
apiVersion: admissionregistration.k8s.io/v1
kind: ValidatingAdmissionPolicyBinding
metadata:
  name: noexecute-needs-time-limit
spec:
  policyName: noexecute-needs-time-limit
  validationActions: ["Deny"]          #!
  matchResources:
    namespaceSelector:
      matchExpressions:
      - key: kubernetes.io/metadata.name
        operator: NotIn
        values: ["kube-system"]        # node agents there legitimately tolerate forever  #!
```

**2. Use `kubectl drain` for maintenance, and don't rely on the taint alone.** Drain cordons the node. Then it evicts the node's pods through the eviction API, whatever their tolerations say (DaemonSet pods are the exception). It still respects PodDisruptionBudgets. In practice, the taint *signals* that a node is going away, and drain is what actually empties it.

**3. RBAC and review.** Limit who can create pods in sensitive namespaces, and check tolerations in CI before manifests reach the cluster.

#### Moving a pod when things change: the descheduler

The second tool is the descheduler. It is a separate add-on, a Kubernetes SIG project that you install with Helm. It runs every few minutes, usually as a CronJob. It looks for running pods that are now in the "wrong" place and **evicts** them. Their controller then creates replacements, and the normal scheduler places those again, this time following the rules. The descheduler never chooses nodes itself.

Two of its plugins matter here. `RemovePodsViolatingNodeAffinity` catches pods whose node no longer has the labels that their required node affinity asks for. `RemovePodsViolatingInterPodAntiAffinity` catches pods that now sit next to pods they should avoid. Evictions respect PodDisruptionBudgets.

```yaml
# Helm values: helm install descheduler descheduler/descheduler -n kube-system -f values.yaml
kind: CronJob
schedule: "*/10 * * * *"                 # check every 10 minutes  #!
deschedulerPolicy:
  profiles:
  - name: fix-affinity
    pluginConfig:
    - name: DefaultEvictor
      args:
        nodeFit: true                    # only evict if another node could take the pod  #!
    - name: RemovePodsViolatingNodeAffinity
      args:
        nodeAffinityType:
        - requiredDuringSchedulingIgnoredDuringExecution
    - name: RemovePodsViolatingInterPodAntiAffinity
    plugins:
      deschedule:
        enabled:
        - RemovePodsViolatingNodeAffinity          #!
        - RemovePodsViolatingInterPodAntiAffinity  #!
```

#### Full example: dedicated GPU nodes

This example puts the pieces together: a label and a taint on the GPU nodes, and a toleration, node affinity and pod anti-affinity on the workload.

<div id="dedicated-gpu-yaml" class="anchor"></div>

```yaml
# 1. The GPU nodes: a label (to be found) and a taint (to keep others out)
#    Usually set in the node group or Karpenter NodePool, not by hand.
apiVersion: v1
kind: Node
metadata:
  name: gpu-node-1
  labels:
    node-type: gpu #!
spec:
  taints: #!
  - key: dedicated #!
    value: gpu
    effect: NoSchedule
---
# 2. The GPU workload: toleration + node affinity + pod anti-affinity
apiVersion: apps/v1
kind: Deployment
metadata:
  name: inference
spec:
  replicas: 3
  selector:
    matchLabels: {app: inference}
  template:
    metadata:
      labels: {app: inference}
    spec:
      tolerations:                     # allowed onto the tainted GPU nodes #!
      - key: dedicated #!
        operator: Equal
        value: gpu
        effect: NoSchedule
      - key: node.kubernetes.io/unreachable
        operator: Exists
        effect: NoExecute #!
        tolerationSeconds: 60          # stay 60 s on an unreachable node, then get evicted #!
      affinity:
        nodeAffinity:                  # sent to the GPU nodes (hard rule) #!
          requiredDuringSchedulingIgnoredDuringExecution: #!
            nodeSelectorTerms:
            - matchExpressions:
              - key: node-type
                operator: In
                values: ["gpu"] #!
        podAntiAffinity:               # spread replicas across nodes (soft rule) #!
          preferredDuringSchedulingIgnoredDuringExecution: #!
          - weight: 100
            podAffinityTerm:
              labelSelector:
                matchLabels: {app: inference}
              topologyKey: kubernetes.io/hostname
      containers:
      - name: server
        image: vllm/vllm-openai:latest
        resources:
          limits:
            nvidia.com/gpu: 1
```

#### Why does this example have two tolerations?

`tolerations` is a list, and each entry tolerates one kind of taint. A pod can tolerate as many taints as it needs. Here the two entries do different jobs.

The first entry matches our own GPU taint (`dedicated=gpu`, `NoSchedule`). It matches the taint we put on the GPU nodes, so it decides *where the pod may go*. `operator: Equal` means the key and the value must both match.

The second entry matches a built-in taint (`node.kubernetes.io/unreachable`, `NoExecute`). Nobody adds this one by hand. Kubernetes adds it on its own when a node stops talking to the control plane, for example after a crash or a lost network. A `NoExecute` taint doesn't only block new pods. It also evicts pods that are already running there. `operator: Exists` matches any taint with that key, whatever its value.

Kubernetes already gives every pod this toleration automatically, with a default of 300 seconds. Writing `tolerationSeconds: 60` yourself only changes the timing. The pod stays on an unreachable node for 60 seconds, and then it is evicted and recreated on a healthy node. For a GPU inference service, 5 minutes on a dead node is a long outage. The downside is that a short network blip could move the pod for no good reason.

So the first entry controls *where the pod may go*, and the second controls *how quickly it leaves* when its node fails.

#### Topology spread constraints: keeping replicas balanced

A `topologySpreadConstraints` rule spreads a group of pods evenly across places, such as zones or nodes. It isn't a box in the picture. But with `whenUnsatisfiable: DoNotSchedule` it acts as another filter. A node is removed if placing the pod there would make the busiest place hold more than `maxSkew` pods above the emptiest one.

- A "place" is set by the `topologyKey`, the same field used in pod affinity. `topology.kubernetes.io/zone` means zones, and `kubernetes.io/hostname` means nodes.
- `DoNotSchedule` makes it a hard rule that filters nodes out. `ScheduleAnyway` makes it soft, so it only lowers a node's score.

How is this different from pod anti-affinity? Anti-affinity says "not where a pod like me already runs", so a hard rule allows only one pod per place. With 6 replicas in 3 zones, 3 of them stay `Pending`. A spread constraint allows several pods per place as long as the places stay balanced. So all 6 run, 2 per zone.

Use anti-affinity for "never two on one node", for example one database replica per node. Use spread constraints for "balance across zones", which suits most web services. Even if you use neither, the scheduler applies a soft default spread across nodes and zones.

```yaml
# 6 replicas spread evenly across 3 zones: 2 per zone.
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 6
  selector:
    matchLabels: {app: web}
  template:
    metadata:
      labels: {app: web}
    spec:
      topologySpreadConstraints: #!
      - maxSkew: 1                                # zones may differ by at most 1 pod #!
        topologyKey: topology.kubernetes.io/zone  # a "place" is a zone #!
        whenUnsatisfiable: DoNotSchedule          # hard rule; ScheduleAnyway = soft #!
        labelSelector:
          matchLabels: {app: web}                 # which pods to count
      containers:
      - name: web
        image: nginx:1.27
```

#### Using pod anti-affinity and topology spread together

A common case is a service that must survive both a **node** failure and a **zone** outage, for example 6 replicas of an API. Each rule covers one level:

- Pod anti-affinity (required, per node) means there are never two replicas on the same node. Losing one node takes down at most one replica.
- Topology spread (per zone) keeps the replicas balanced across zones. Losing a zone takes down about a third of them instead of half.

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 6
  selector:
    matchLabels: {app: api}
  template:
    metadata:
      labels: {app: api}
    spec:
      affinity:
        podAntiAffinity:
          requiredDuringSchedulingIgnoredDuringExecution: #!
          - labelSelector:
              matchLabels: {app: api}
            topologyKey: kubernetes.io/hostname      # at most one per NODE #!
      topologySpreadConstraints:
      - maxSkew: 1
        topologyKey: topology.kubernetes.io/zone     # balanced across ZONES #!
        whenUnsatisfiable: DoNotSchedule #!
        labelSelector:
          matchLabels: {app: api}
      containers:
      - name: api
        image: my-company/api:4.2
```

Both rules are filters, and a node must pass **every** filter. So the scheduler keeps only the nodes that have no `api` replica yet **and** sit in a zone that won't get too far ahead of the others. With 3 zones of 3 nodes each, you end up with 2 replicas per zone, each on its own node.

The two rules can clash. Say zone c has only one node. Anti-affinity lets zone c hold just one replica. The spread rule then limits the other zones to 2 each, because they can be at most 1 ahead of zone c. Only 5 replicas can run, and the 6th stays `Pending`, even though zones a and b have empty nodes. There are three fixes: add a node to zone c, set `whenUnsatisfiable: ScheduleAnyway` so the zone spread becomes a preference, or make the anti-affinity `preferred`.

Could topology spread do both jobs on its own? Yes. You list two constraints, one with `topologyKey: kubernetes.io/hostname` and one with the zone key, each with `maxSkew: 1`. There is one difference. Once every node has a replica, a per-node spread allows a second replica on a node. Required anti-affinity never does.

```yaml
# Topology spread doing both jobs: one constraint per node, one per zone.
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 6
  selector:
    matchLabels: {app: api}
  template:
    metadata:
      labels: {app: api}
    spec:
      topologySpreadConstraints:                       # no podAntiAffinity needed
      - maxSkew: 1
        topologyKey: kubernetes.io/hostname            # balanced across NODES #!
        whenUnsatisfiable: DoNotSchedule
        labelSelector:
          matchLabels: {app: api}
      - maxSkew: 1
        topologyKey: topology.kubernetes.io/zone       # balanced across ZONES #!
        whenUnsatisfiable: DoNotSchedule
        labelSelector:
          matchLabels: {app: api}
      containers:
      - name: api
        image: my-company/api:4.2
```

With 9 nodes this gives the same result as before: one replica per node, and 2 per zone. Scale to 12 replicas and the two versions behave differently. Here, replicas 10 to 12 can double up on nodes, as long as nodes and zones stay within 1 of each other. The anti-affinity version leaves them `Pending`, because every node already has one.

#### Port conflicts

If the pod asks for a `hostPort`, say port 80 on the EC2 instance, and another pod on that node already uses it, the node is out. Two tenants can't share one mailbox.

```yaml
apiVersion: v1
kind: Pod
metadata:
  name: edge-proxy
spec:
  containers:
  - name: proxy
    image: nginx:1.27
    ports:
    - containerPort: 8080
      hostPort: 80       # only one pod per node can claim host port 80 #!
```

#### Filtering for GPUs

For GPUs, these same filters do the steering. Node labels pick the GPU model. A taint keeps other pods off the GPU nodes. The GPU count is checked just like CPU and memory. The next deep dive, [Kubernetes and GPU](#d-gpu), covers how GPUs are advertised to the scheduler, how to steer pods to the right one, and Dynamic Resource Allocation.

#### Filtering runs one pod at a time

Filtering looks at one pod at a time. The workers of a distributed job are judged separately, and that is the root of the [gang problem](#d02-2). Setting `parallelism` doesn't fix this. It only creates the pods together. "All 8 or none" needs something that knows the pods belong together:

- a queue in front of the scheduler, such as **Kueue**, which admits the whole job only when there is room for all of it ([Volcano vs. Kueue](#d02-6));
- a batch scheduler such as **Volcano**, **KAI** or **YuniKorn**, running as a second scheduler (see [what a second scheduler changes](#d01-9) and [the landscape](#d02-7), both in [Kubernetes Multi-Scheduler](#d-multischeduler));
- the **coscheduling plugin** (a PodGroup with `minMember`), or the native **Workload API** from Kubernetes 1.35 (beta in 1.37, off by default). Both are covered in [gang scheduling](#d02-2).

```yaml
# 8 workers that must all run together, but nothing here says so.
# parallelism only lets the Job controller create 8 pods at once; it does NOT
# make them a gang. The default scheduler filters and places each pod on its
# own: with 6 free GPUs, 6 start (and sit idle) while 2 stay Pending.
apiVersion: batch/v1
kind: Job
metadata:
  name: distributed-train
spec:
  parallelism: 8 #!
  completions: 8
  completionMode: Indexed
  template:
    spec:
      restartPolicy: Never
      containers:
      - name: worker
        image: my-company/trainer:2.0
        resources:
          limits:
            nvidia.com/gpu: 1 #!
```

### Phase 2: scoring plugins

Three nodes pass filtering. But a team notices that the scheduler keeps putting their pods on the same node, even though another node is nearly empty. One day it places a critical API pod on a node that is already 90% full, and the API slows down. Why did the scheduler prefer that node?

![Phase 2: scoring plugins](diagrams/sections/d01-3.svg)

Once filtering has cut down the list, the **scoring phase** (also called the ranking phase) picks the best of the nodes that can run the pod. Every remaining node goes through several priority functions. Each one gives the node a score, and the node with the highest total wins.

#### LeastAllocated: the "spreader"

This is the default strategy of the NodeResourcesFit plugin. It compares requested CPU and memory with capacity and gives emptier nodes higher scores. That spreads pods out and helps availability. On EKS you can switch it to MostAllocated (packing) for the whole cluster with a cluster setting. You can also set the weights of CPU, memory and GPUs there. You don't need a second scheduler for this ([AWS docs](https://docs.aws.amazon.com/eks/latest/userguide/control-plane-configuration.html)).

#### BalancedResourceAllocation: the "balancer"

This plugin keeps CPU and memory use even on each node. Say a pod needs a lot of memory. A node with lots of free CPU but almost no free RAM scores lower for that pod. This stops nodes from becoming lopsided.

You don't need to install or enable it. It is one of the scheduler's built-in scoring plugins and it is on by default, so every cluster already uses it.

For each node, it looks at the share of CPU and the share of memory that would be **reserved** if the pod landed there. Like the fit check, it uses the pods' *requests* and ignores real usage.

The closer those two shares are to each other, the higher the score. Take a memory-heavy pod (`memory: 8Gi`, `cpu: 250m`). Put it on a node that is already 90% booked on memory and 20% on CPU, and the node gets even more lopsided, so it scores low. A node at 50% and 45% scores high.

Your pods control only their requests, and accurate requests are what make this plugin useful. A scheduler configuration can change two things: the plugin's weight compared with the other scoring plugins, and which resources it balances. By default it balances CPU and memory, and you can add GPUs, for example. Both settings live in the scheduler's configuration. Pod YAML can't set them:

```yaml
apiVersion: kubescheduler.config.k8s.io/v1
kind: KubeSchedulerConfiguration
profiles:
- schedulerName: default-scheduler
  plugins:
    score:
      enabled:
      - name: BalancedResourceAllocation
        weight: 2                     # counts double vs. other scoring plugins (default 1) #!
  pluginConfig:
  - name: BalancedResourceAllocation
    args:
      resources:                      # which resources to keep in balance #!
      - name: cpu
        weight: 1
      - name: memory
        weight: 1
      - name: nvidia.com/gpu          # e.g. also balance GPUs against CPU and memory #!
        weight: 1
```

On EKS you can't edit the default scheduler's configuration. Changing these settings needs a second scheduler that pods opt into with `schedulerName`.

#### ImageLocality: the "speedster"

ImageLocality gives higher scores to nodes that already have the pod's images on local disk, say a 2 GB Java image. Then the pod skips the download and starts faster. Bigger cached images count more, because skipping their download saves more time. The points are also scaled by how many nodes already have the image. This is called **spread scaling**.

Spread scaling guards against a trap. Say a new image exists on only 1 of 100 nodes. If that node got full points, every new pod using that image would pile onto that one node. The cluster would end up unbalanced, and the scheduler would never spread the image to other nodes.

So the image's points are multiplied by the share of nodes that already have it:

```text
points ≈ image size × (nodes that have the image ÷ all nodes)
```

| The image is on… | Scaling factor | Points for a node that has it |
|---|---|---|
| 1 of 100 nodes | 0.01 | almost nothing |
| 50 of 100 nodes | 0.5 | half |
| 100 of 100 nodes | 1.0 | full |

An image cached on only a few nodes gives very little advantage, and the pod is placed mostly for other reasons. An image that is already almost everywhere counts fully.

#### Node and inter-pod affinity: the "socialite"

This plugin handles your *preferred* (soft) rules, such as "I'd like to run near my database". Nodes in the same rack or zone as the database score higher. It is the main score you can steer from the pod spec, together with soft topology spread and `PreferNoSchedule` taints. Kubernetes works out the other scores by itself.

```yaml
# Three soft preferences a pod (or a node) can express. None of them can
# block scheduling; they only add or remove scoring points.
apiVersion: v1
kind: Node
metadata:
  name: node-old-1
spec:
  taints:
  - key: hardware
    value: old
    effect: PreferNoSchedule         # 3. "avoid me if you can" (TaintToleration score) #!
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: reports-api
spec:
  replicas: 3
  selector:
    matchLabels: {app: reports-api}
  template:
    metadata:
      labels: {app: reports-api}
    spec:
      affinity:
        podAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:   # 1. soft: scored, never filtered #!
          - weight: 80                                      # how much this wish counts (1-100) #!
            podAffinityTerm:
              labelSelector:
                matchLabels: {app: postgres}                # "near my database"
              topologyKey: topology.kubernetes.io/zone      # "near" = same zone #!
      topologySpreadConstraints:
      - maxSkew: 1
        topologyKey: kubernetes.io/hostname
        whenUnsatisfiable: ScheduleAnyway                   # 2. soft spread: scored, not filtered #!
        labelSelector:
          matchLabels: {app: reports-api}
      containers:
      - name: api
        image: my-company/reports-api:1.4
```

#### The default-weights trap

Most of these plugins have the same small weight, 1 or 2. In a large cluster that can lead to poor choices, and that is what happened to the team above. The full node won because it already had the image cached, and the CPU contention only showed up later.

#### Bin-packing GPU training

For GPU training I switch NodeResourcesFit to **MostAllocated** (bin-packing) and give `nvidia.com/gpu` a higher weight than CPU and memory.

```yaml
# A separate profile for GPU training, so ordinary pods keep the default spread.
# On EKS this runs in your own kube-scheduler (a second scheduler).
apiVersion: kubescheduler.config.k8s.io/v1
kind: KubeSchedulerConfiguration
profiles:
- schedulerName: default-scheduler        # unchanged: LeastAllocated (spread)
- schedulerName: gpu-binpack              # GPU training pods opt in to this one #!
  pluginConfig:
  - name: NodeResourcesFit
    args:
      scoringStrategy:
        type: MostAllocated               # pack: prefer the FULLEST node that still fits #!
        resources:
        - name: nvidia.com/gpu
          weight: 5                       # GPUs dominate the "how full" score #!
        - name: cpu
          weight: 1
        - name: memory
          weight: 1
---
apiVersion: batch/v1
kind: Job
metadata:
  name: finetune
spec:
  template:
    spec:
      schedulerName: gpu-binpack          # use the packing profile #!
      restartPolicy: Never
      containers:
      - name: trainer
        image: my-company/trainer:2.0
        resources:
          limits:
            nvidia.com/gpu: 2
```

Packing leaves whole nodes empty, so the autoscaler can remove them. For example, take 4 GPU nodes with 8 GPUs each, and 8 training pods that each need 1 GPU:

| Strategy | Where the 8 pods land | Result |
|---|---|---|
| **Spread** (LeastAllocated, the default) | 2 pods on each of the 4 nodes | All 4 nodes busy, each only 25% used |
| **Pack** (MostAllocated) | All 8 pods on node 1 | Node 1 full; nodes 2, 3 and 4 **completely empty** |

Only packing saves money. The cluster autoscaler (or Karpenter) removes a node only when nothing important runs on it. Spreading leaves no empty node, so nothing can be removed. Packing leaves three empty nodes that can be shut down.

That matters when a GPU node costs tens of dollars an hour. A p4d.24xlarge (8 A100s) costs roughly $20–40 an hour on demand, depending on region and pricing. Removing three idle ones saves around $60–120 an hour, which is over $1,000 a day. For cheap CPU nodes the difference is small. For GPU nodes it is large.

The cost is a bigger blast radius per node. "Blast radius" means how much breaks when one thing fails. With all 8 pods on node 1, losing that node kills all 8 at once. Spread out, a node failure took down only 2. For a training job that is often fine, because it restarts from its last checkpoint anyway. For a critical service, such as a web API with 8 replicas, losing them all at once is an outage.

That is why packing gets its own profile and the default stays as it is:

- training Jobs opt in with `schedulerName: gpu-binpack` and get packed, which is cheap;
- critical services keep the default scheduler and stay spread out, which is resilient.

### Score × weight

In a design review, a new engineer asks how the scheduler turns "points" into a decision. "If one plugin likes node A and another likes node B, who wins?" You want to explain it on a whiteboard in two minutes.

![Score × weight](diagrams/sections/d01-4.svg)

The picture is a worked example with one pod, two nodes and three of the scoring plugins. The real scheduler runs all seven, but three are enough to see how it works.

#### The pod and the two nodes

`web-api` requests 2 CPU, uses a 1.2 GB image and has a *preferred* rule for zone `us-east-1a`. Node A is in zone a, fairly empty, and doesn't have the image. Node B is in zone b, busier, and has the image cached. Both pass filtering, so scoring decides.

```yaml
# The pod from the picture: what each plugin reads from it
apiVersion: v1
kind: Pod
metadata:
  name: web-api
spec:
  affinity:
    nodeAffinity:
      preferredDuringSchedulingIgnoredDuringExecution:   # read by NodeAffinity #!
      - weight: 80                                      # ranks this preference INSIDE NodeAffinity #!
        preference:
          matchExpressions:
          - key: topology.kubernetes.io/zone
            operator: In
            values: ["us-east-1a"]
  containers:
  - name: api
    image: my-company/web-api:2.3        # 1.2 GB; read by ImageLocality #!
    resources:
      requests:
        cpu: "2"                         # read by NodeResourcesFit #!
        memory: 2Gi
```

#### The score: 0 to 100, one per plugin per node

Each plugin asks its own question and grades every node from 0 to 100. The score measures *quality*: how good this node is by that plugin's standard. Older material calls it a "priority", which was the name before Kubernetes 1.19.

- **NodeResourcesFit (LeastAllocated)** counts the node's requests *including this pod's*. Node A would have 4 of 10 cores requested, so it is 60% free and scores 60. Node B would have 8 of 10, so it is 20% free and scores 20. In a real cluster the plugin does this for CPU and memory and averages them. The example uses CPU only.
- **ImageLocality** gives node B a high score (90) because it already has the 1.2 GB image. Node A has nothing cached, so it gets 0. Spread scaling would lower B's score if only a few nodes had the image.
- **NodeAffinity** works in two steps. First it adds up the `weight`s of the pod's preferred rules that each node matches. Node A matches the zone-a rule (`weight: 80`), so its raw score is **80**. Node B matches nothing, so it gets **0**. Then the plugin scales the raw scores so the best node gets 100. Node A's 80 becomes **100**, and node B stays at 0. That is why the 80 from the YAML shows up as 100 in the picture.

#### The weight: the multiplier

The weight measures *importance*. It is set per plugin in the scheduler's configuration, never in the pod. The defaults here are NodeResourcesFit 1, ImageLocality 1 and NodeAffinity 2.

```yaml
# Where the plugin weights live: the scheduler's configuration, not the pod.
# These are the defaults; you don't need to write them. Changing them on EKS
# needs your own scheduler (a second scheduler).
apiVersion: kubescheduler.config.k8s.io/v1
kind: KubeSchedulerConfiguration
profiles:
- schedulerName: default-scheduler
  plugins:
    score:
      enabled:
      - name: NodeResourcesFit
        weight: 1
      - name: ImageLocality
        weight: 1                        # the picture's "what if": set 3 and node B wins #!
      - name: NodeAffinity
        weight: 2 #!
```

#### Who decides the plugin weights?

The Kubernetes project sets the defaults. The scheduler's maintainers, the Kubernetes SIG Scheduling group, chose them, and they are built into kube-scheduler's code. Every cluster uses them unless someone overrides them:

| Plugin | Default weight |
|---|---|
| TaintToleration | 3 |
| NodeAffinity | 2 |
| InterPodAffinity | 2 |
| PodTopologySpread | 2 |
| NodeResourcesFit | 1 |
| BalancedResourceAllocation | 1 |
| ImageLocality | 1 |

There is a pattern behind the numbers. Things someone asked for directly count more: a `PreferNoSchedule` taint, a preferred affinity, a soft spread. Housekeeping that the scheduler works out by itself counts less: "prefer emptier nodes", "keep CPU and memory balanced", "the image is already here".

The cluster operator can override them. Whoever runs the scheduler, usually a platform team, can change any weight in its `KubeSchedulerConfiguration`, as in the YAML above.

On EKS, AWS runs the default scheduler and exposes only one scoring setting. That setting controls whether NodeResourcesFit spreads or packs, and the weights of CPU, memory and GPUs inside it ([AWS docs](https://docs.aws.amazon.com/eks/latest/userguide/control-plane-configuration.html)). The plugin weights above always apply. Different plugin weights need your own scheduler (a second scheduler, or a profile in it), chosen with `schedulerName`.

Pod authors can't change plugin weights at all. The only weights a pod controls are the ones inside its own preferred rules, like the `weight: 80`. Those only rank the pod's preferences inside one plugin's score.

#### Points and the final score

For each plugin, points = score × weight. The final score is the sum of the points. Node A gets 60 + 0 + 200 = **260**. Node B gets 20 + 90 + 0 = **110**. So node A wins, even though node B had the image.

That answers the engineer's question. Here ImageLocality prefers B, while the other two plugins prefer A, and the weights settle it. Raise ImageLocality's weight to 3 and B wins, 290 against 260. That is the box at the bottom of the picture.

#### Two different weights: don't mix them up

The `weight: 80` in the pod's preferred rule only matters *inside* NodeAffinity's own score. It ranks the pod's preferences against each other. With a single rule, any weight from 1 to 100 ends up as 100 after scaling. It starts to matter once there are several rules. For example, with rules weighted 80 and 20, a node matching both gets a raw 100, and a node matching only the second gets 20. They scale to 100 and 20.

The plugin weight (×2 in the picture) is a different thing. It multiplies NodeAffinity's whole score against the other plugins.

#### A pod with no rules is still scored

Say a Deployment says nothing about placement. The built-in plugins still grade every node with their default weights. NodeResourcesFit, BalancedResourceAllocation, ImageLocality and the default topology spread make the decision. NodeAffinity and InterPodAffinity give every node 0, so they change nothing. A plain pod still gets a sensible placement, based on spreading, balance and image caching.

```yaml
# No nodeSelector, no affinity, no tolerations: placement is still scored
apiVersion: apps/v1
kind: Deployment
metadata:
  name: plain-app
spec:
  replicas: 3
  selector:
    matchLabels: {app: plain-app}
  template:
    metadata:
      labels: {app: plain-app}
    spec:
      containers:
      - name: app
        image: my-company/plain-app:1.0   # ImageLocality: is it cached on the node? #!
        resources:
          requests:                        # NodeResourcesFit + BalancedResourceAllocation #!
            cpu: 500m
            memory: 512Mi
# Also scoring: the default topology spread (keeps the 3 replicas apart)
# and TaintToleration (nodes with a PreferNoSchedule taint lose points).
# NodeAffinity and InterPodAffinity give every node 0: there are no rules.
```

#### A preferred rule must have a weight

The weight has to be between 1 and 100. If you leave it out, the API server rejects the object. `kubectl apply` fails before the scheduler ever sees the pod.

```yaml
# Rejected: a preferred rule without a weight
apiVersion: v1
kind: Pod
metadata:
  name: web
spec:
  affinity:
    nodeAffinity:
      preferredDuringSchedulingIgnoredDuringExecution:
      - preference:                        # no "weight:" line #!
          matchExpressions:
          - key: topology.kubernetes.io/zone
            operator: In
            values: ["us-east-1a"]
  containers:
  - name: web
    image: nginx:1.27
# kubectl apply -f web.yaml
# The Pod "web" is invalid:
#   spec.affinity.nodeAffinity.preferredDuringSchedulingIgnoredDuringExecution[0].weight:
#   Invalid value: 0: must be in the range 1-100 #!
#
# Fix: add "- weight: 50" (any value from 1 to 100) above "preference:".
```

### When a preferred affinity loses

A team adds a *preferred* pod affinity so their API runs on the same node as its Redis cache. They also add a soft rule to spread API replicas across zones. Most API pods end up next to the cache. But a new replica lands on another node. That node is emptier, it is in a zone with no API pods yet, and it already has the API image cached from an earlier pod. The team asks why their affinity rule "lost".

```yaml
# The cache, and the API that would like to run next to it
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cache
spec:
  replicas: 1
  selector:
    matchLabels: {app: cache} #!
  template:
    metadata:
      labels: {app: cache}                   # the label the API's affinity looks for
    spec:
      containers:
      - name: redis
        image: redis:7
        resources:
          requests: {cpu: "1", memory: 20Gi} # memory-heavy: makes its node lopsided
---
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 3
  selector:
    matchLabels: {app: api}
  template:
    metadata:
      labels: {app: api}
    spec:
      affinity:
        podAffinity:
          preferredDuringSchedulingIgnoredDuringExecution:   # wish 1: next to the cache #!
          - weight: 100
            podAffinityTerm:
              labelSelector:
                matchLabels: {app: cache} #!
              topologyKey: kubernetes.io/hostname
      topologySpreadConstraints:                            # wish 2: spread across zones #!
      - maxSkew: 1
        topologyKey: topology.kubernetes.io/zone
        whenUnsatisfiable: ScheduleAnyway                   # soft: scored, not filtered #!
        labelSelector:
          matchLabels: {app: api}
      containers:
      - name: api
        image: my-company/api:1.4            # 1.8 GB
        resources:
          requests: {cpu: "1", memory: 2Gi}
# See where they landed: kubectl get pods -l 'app in (api, cache)' -o wide
```

![When a preferred affinity loses](diagrams/sections/d01-5.svg)

The picture shows two candidate nodes for one new `api` replica, the plugins that grade them differently, and two ways to make the affinity win. Every number is worked out under "How the numbers are calculated" below.

#### The setup

Both nodes have 8 CPU and 32 GiB. Node 2 (zone b) runs the Redis cache, which requests a lot of memory. Node 1 (zone a) is lightly used and still has the `api` image from an earlier `api` pod. Zone b already has two `api` replicas, on another node. Zone a has none.

![The tug of war: one pod, two nodes](diagrams/extra/affinity-tug.svg)

This picture shows the two nodes side by side: what each node has, and the points it earns. Only your affinity favours node 2. Your spread rule and three built-in plugins favour node 1.

#### How the vote goes

On its own, the affinity would win. InterPodAffinity gives node 2 a grade of 100, because it is the only node with a cache pod, and node 1 a grade of 0. At its default weight of 2, that is 200 points for node 2.

Three built-in plugins prefer node 1: NodeResourcesFit (75 vs 34.4), BalancedResourceAllocation (100 vs 84.4) and ImageLocality (89.8 vs 0), each at weight 1.

Together, those three still can't beat the affinity. Without the spread rule, node 1 would total 75 + 100 + 89.8 = **264.8** and node 2 would total 34.4 + 84.4 + 200 = **318.8**, so the affinity would win. A weight-1 plugin can favour one node by at most 100 points, and in practice these three come in well under 200 combined.

Your spread rule tips the balance. It prefers the zone with fewer `api` pods. Zone a has 0 and zone b has 2, so node 1 gets 100 × 2 = **200** and node 2 gets 0.

The result: node 1 gets 75 + 100 + 89.8 + 200 = **464.8**, node 2 gets 34.4 + 84.4 + 0 + 0 + 200 = **318.8**, and node 1 wins. Your two soft rules disagreed, and the spread rule plus the built-in plugins outvoted the affinity. A preferred affinity is one vote among several. It is never a guarantee.

#### How the numbers are calculated

Both nodes have 8 CPU and 32 GiB allocatable. The new `api` pod requests 1 CPU and 2 GiB, and every plugin counts it as if it were already placed. The cluster has 4 nodes. The 1.8 GB `api` image is cached on 2 of them: node 1, and node 4, which runs the two zone-b replicas.

| | Already requested | CPU share (incl. new pod) | Memory share (incl. new pod) |
|---|---|---|---|
| Node 1 | 1 CPU, 6 GiB (a few small pods) | 2 of 8 → **25%** | 8 of 32 → **25%** |
| Node 2 | 3 CPU, 24 GiB (cache: 1 CPU, 20 GiB; others: 2 CPU, 4 GiB) | 4 of 8 → **50%** | 26 of 32 → **81.25%** |

```text
1. NodeResourcesFit (LeastAllocated): average share left free
   score = average over CPU and memory of (1 − share) × 100
   Node 1: ((1 − 0.25) + (1 − 0.25)) ÷ 2 × 100     = 75
   Node 2: ((1 − 0.50) + (1 − 0.8125)) ÷ 2 × 100   = 34.375 ≈ 34.4

2. BalancedResourceAllocation: how close the CPU and memory shares are
   score = (1 − standard deviation of the shares) × 100
         = 100 − |CPU share − memory share| × 50     (with two resources)
   Node 1: 100 − |25% − 25%| × 50                  = 100
   Node 2: 100 − |50% − 81.25%| × 50               = 84.375 ≈ 84.4

3. ImageLocality: image size, scaled by how many nodes have it
   sum   = image size × (nodes with the image ÷ all nodes)
   score = (sum − 23 MB) ÷ (1000 MB − 23 MB) × 100, kept within 0–100
   Node 1: 1800 MB × 2 ÷ 4 = 900 MB → (900 − 23) ÷ 977 × 100 = 89.8
   Node 2: image not on the node                   = 0

4. PodTopologySpread (your soft per-zone rule): fewer api pods in the zone is better
   raw = api pods already in the node's zone; then scaled, fewest = 100, most = 0
   Node 1: zone a has 0 → 100                      Node 2: zone b has 2 → 0

5. InterPodAffinity (your preferred rule, weight 100 in the pod)
   raw = 100 for each cache pod on the node; then scaled, best = 100
   Node 1: no cache pod → 0                        Node 2: one cache pod → 100
```

A few notes on the math:

- TaintToleration and NodeAffinity are left out on purpose. They give both nodes the same score (no taints, no node rules), so they add the same amount to each total and can't change the winner.
- The scheduler works in whole numbers and rounds each score down, so 34.375 becomes 34. That changes the totals slightly, but not the winner.
- The spread rule is written out in the YAML for a reason. A pod that has its own `topologySpreadConstraints` uses only those. The scheduler's built-in default spread applies only to pods that have none.

#### Choice A: make it a hard rule (filtering)

Change `preferredDuringSchedulingIgnoredDuringExecution` to `requiredDuringSchedulingIgnoredDuringExecution`. The rule moves from scoring to filtering. Node 1 has no cache pod, so it is removed before scoring, and node 2 is the only candidate left. The downside: if node 2 is full, the pod waits in `Pending`.

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: api
spec:
  replicas: 3
  selector:
    matchLabels: {app: api}
  template:
    metadata:
      labels: {app: api}
    spec:
      affinity:
        podAffinity:
          requiredDuringSchedulingIgnoredDuringExecution:   # now a filter, not a score #!
          - labelSelector:
              matchLabels: {app: cache} #!
            topologyKey: kubernetes.io/hostname #!
      containers:
      - name: api
        image: my-company/api:1.4
```

#### Choice B: change the scheduler configuration (advanced)

Keep the rule preferred, but give the InterPodAffinity plugin a higher weight in a `KubeSchedulerConfiguration` profile. Node 2 has 118.8 points from the other plugins, so it needs more than 464.8 − 118.8 = 346 points from affinity. Weight 3 gives 418.8, which still loses. Weight **4** gives 518.8, which wins. On EKS you can't change the default scheduler, so this runs as a second scheduler that pods choose with `schedulerName`.

```yaml
# config file passed to a kube-scheduler you run yourself (--config)
apiVersion: kubescheduler.config.k8s.io/v1
kind: KubeSchedulerConfiguration
profiles:
- schedulerName: affinity-first-scheduler #!
  plugins:
    score:
      enabled:
      - name: InterPodAffinity
        weight: 4                       # was 2: node 2 gets 118.8 + 400 = 518.8 > 464.8 (3 gives 418.8) #!
```

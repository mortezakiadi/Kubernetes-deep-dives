#!/usr/bin/env python3
"""Builds the site from content/: a home page (index.html) plus one page per deep dive, design, note and appendix."""
import html
import pathlib
import re

import markdown
from bs4 import BeautifulSoup, NavigableString, Tag

ROOT = pathlib.Path(__file__).resolve().parent



def _indent_lists(md):
    """Python-Markdown needs 4 spaces for nested lists; content uses 2. Double list indents outside code fences."""
    out, fence = [], False
    for line in md.split("\n"):
        if line.lstrip().startswith("```"):
            fence = not fence
        elif not fence:
            m = re.match(r"^((?:> )?)( +)(- |\d+\. )", line)
            if m:
                line = m.group(1) + m.group(2) * 2 + line[m.end(2):]
        out.append(line)
    return "\n".join(out)


def _bq_fences(md):
    """Fenced code inside blockquotes ("> ```yaml"): Python-Markdown can't render these,
    so swap each for a placeholder paragraph and return the rendered blocks."""
    blocks = {}
    def rep(m):
        prefix, lang, body = m.group(1), m.group(2), m.group(3)
        code = "\n".join(re.sub(r"^>\s?", "", l)[len(prefix) - 2:] if len(prefix) > 2 else re.sub(r"^>\s?", "", l)
                         for l in body.split("\n"))
        key = f"BQCODE{len(blocks)}X"
        blocks[key] = f'<pre><code class="language-{lang}">{html.escape(code, quote=False)}\n</code></pre>'
        return f"{prefix}{key}\n>"
    md = re.sub(r"^(> *)```(\w+)\n((?:>.*\n)*?)> *```$", rep, md, flags=re.M)
    return md, blocks

def _list_fences(md):
    """A fenced block between two nested bullets ends the list, so Python-Markdown turns the next
    indented bullet into a code block. Swap such a block for a placeholder line kept inside the
    bullet above it, and return the rendered blocks to put back after rendering."""
    lines, blocks, out, i = md.split("\n"), {}, [], 0
    while i < len(lines):
        if not re.match(r"^```", lines[i]):
            out.append(lines[i]); i += 1; continue
        j = i + 1
        while j < len(lines) and not re.match(r"^```[ ]*$", lines[j]):
            j += 1
        k = j + 1
        while k < len(lines) and lines[k].strip() == "":
            k += 1
        nxt = re.match(r"^( +)(?:- |\d+\. )", lines[k]) if j < len(lines) and k < len(lines) else None
        if not nxt:
            out.extend(lines[i:j + 1]); i = j + 1; continue
        key = f"LISTCODE{len(blocks)}X"
        blocks[key] = markdown.markdown("\n".join(lines[i:j + 1]), extensions=["extra", "sane_lists"])
        # an unbroken line after the bullet keeps the list tight; the block is swapped in after rendering
        while out and out[-1].strip() == "":
            out.pop()
        out.append(" " * (len(nxt.group(1)) * 2 + 4) + key)
        i = k
    return "\n".join(out), blocks
def _size(src):
    """width/height of an SVG, so the page doesn't jump while pictures load"""
    try:
        head = (ROOT / src).read_text(encoding="utf-8", errors="ignore")[:3000]
    except OSError:
        return ""
    m = re.search(r'<svg[^>]*?viewBox="\s*[-\d.]+[ ,]+[-\d.]+[ ,]+([\d.]+)[ ,]+([\d.]+)', head, re.S)
    w = re.search(r'<svg[^>]*?\swidth="([\d.]+)(?:px)?"', head, re.S)
    h = re.search(r'<svg[^>]*?\sheight="([\d.]+)(?:px)?"', head, re.S)
    if w and h:
        return f' width="{round(float(w.group(1)))}" height="{round(float(h.group(1)))}"'
    if m:
        return f' width="{round(float(m.group(1)))}" height="{round(float(m.group(2)))}"'
    return ""


def read_md(path, open_layout=False):
    text = path.read_text(encoding="utf-8")
    meta, body = {}, text
    m = re.match(r"^---\n(.*?)\n---\n(.*)$", text, re.S)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip().strip('"')
        body = m.group(2)
    body, bq = _bq_fences(body)
    body, lf = _list_fences(body)
    out = markdown.markdown(_indent_lists(body), extensions=["extra", "sane_lists"])
    for k, v in {**bq, **lf}.items():
        out = re.sub(r"<p>\s*" + k + r"\s*</p>", lambda _m, v=v: v, out).replace(k, v)
    # Turn standalone images into zoomable diagram figures.
    def fig(mm):
        alt, src = html.unescape(mm.group(1)), mm.group(2)
        a = html.escape(alt)
        return (f'<figure class="diagram"><button class="open" type="button" data-src="{src}" data-title="{a}" '
                f'aria-label="Open diagram full screen: {a}"><img src="{src}" alt="Diagram: {a}"{_size(src)} '
                f'decoding="async"><span class="hint">Open full screen</span></button></figure>')
    out = re.sub(r'<p><img alt="([^"]*)" src="([^"]+)"\s*/?></p>', fig, out)
    # Give every section heading an anchor: the id of its diagram (e.g. d01-3),
    # or a slug of the heading text when the section has no diagram. Sub-headings (h4) get a slug too.
    parts = re.split(r'(<h[34](?: id="[^"]*")?>.*?</h[34]>)', out)
    used = set()
    for i, p in enumerate(parts):
        mh = re.fullmatch(r'<h([34])(?: id="([^"]*)")?>(.*?)</h[34]>', p)
        if not mh:
            continue
        lvl, given, inner = mh.group(1), mh.group(2), mh.group(3)
        nxt = ""
        for q in parts[i + 1:]:
            if q.startswith("<h3"):
                break
            nxt += q
        ms = re.search(r'data-src="diagrams/(?:sections|designs|appendix|posts)/([^"/]+)\.svg"', nxt)
        if given:
            hid = given
        elif lvl == "3" and ms:
            hid = ms.group(1)
        else:
            text = re.sub(r"<[^>]+>", "", inner)
            hid = meta.get("id", "s") + "-" + re.sub(r"[^a-z0-9]+", "-", html.unescape(text).lower()).strip("-")
        base, k = hid, 2
        while hid in used:
            hid = f"{base}-{k}"; k += 1
        used.add(hid)
        parts[i] = f'<h{lvl} id="{hid}">{inner}</h{lvl}>'
    body_html = highlight("".join(parts))
    return meta, (body_html if open_layout else accordionize(body_html))


def toc(body_html, url="", label="Sections on this page"):
    items = re.findall(r'<h([34]) id="([^"]+)">(.*?)</h[34]>', body_html)
    if sum(1 for l, _, _ in items if l == "3") < 2 and len(items) < 3:
        return ""
    out, open_sub = [], False
    for lvl, i, t in items:
        t = re.sub("<[^>]+>", "", t)
        if lvl == "3":
            if open_sub:
                out.append("</ol></li>"); open_sub = False
            elif out:
                out.append("</li>")
            out.append(f'<li><a href="{url}#{i}">{t}</a>')
        else:
            if not out:
                out.append("<li>")
            if not open_sub:
                out.append('<ol class="sub">'); open_sub = True
            out.append(f'<li><a href="{url}#{i}">{t}</a></li>')
    out.append("</ol></li>" if open_sub else "</li>")
    return f'<nav class="toc" aria-label="{label}"><p class="toc-h">On this page</p><ol>{"".join(out)}</ol></nav>'


# ---- key-term highlighting: first use of each term per block ----
_ACTIONS = [r"filter(?:s|ed|ing)?", r"scor(?:e|es|ed|ing)", r"bind(?:s|ing)?", r"preempt(?:s|ed|ing|ion)?",
            r"evict(?:s|ed|ing|ion)?", r"admit(?:s|ted|ting)?", r"admission", r"borrow(?:s|ed|ing)?", r"throttl(?:e|es|ed|ing)",
            r"reclaim(?:s|ed|ing)?", r"autoscal(?:e|es|ed|ing)", r"scale[sd]? (?:up|down|out|to zero)", r"scale-to-zero",
            r"bin-pack(?:s|ed|ing)?", r"checkpoint(?:s|ed|ing)?", r"cordon(?:s|ed)?", r"drain(?:s|ed|ing)?",
            r"consolidat(?:e|es|ed|ing|ion)", r"requeu(?:e|es|ed|ing)", r"quantiz(?:e|es|ed|ing|ation)",
            r"spread(?:s|ing)?", r"force-detach(?:es|ed|ing)?", r"rotat(?:e|es|ed|ing|ion)"]
_CONCEPTS_I = [r"gang scheduling", r"all-or-nothing", r"fair[- ]sharing", r"quotas?", r"cohorts?", r"topology-aware(?: scheduling| routing)?",
             r"Dynamic Resource Allocation", r"time[- ]slicing", r"cgroups?(?: v[12])?", r"OOM[- ]?kill(?:s|ed|er)?",
             r"KV[- ]cache", r"prefix cach(?:e|ing)", r"prefill", r"decode", r"requests and limits", r"device plugin",
             r"guardrails?", r"disaggregated serving", r"token exchange", r"envelope encryption", r"hallucinations?",
             r"LLM-as-a-judge", r"tensor parallelism", r"pipeline parallelism", r"all-reduce", r"rendezvous",
             r"page cache", r"working set(?: size)?", r"write amplification", r"jumbo frames", r"prefix delegation",
             r"ENI trunking", r"trunk ENI", r"branch ENI", r"VPC endpoints?", r"node affinity", r"pod affinity",
             r"(?:pod )?anti-affinity", r"affinity", r"taints?", r"tolerations?", r"topology spread(?: constraints)?",
             r"user namespaces?", r"agent card", r"vector database", r"embedding(?: model)?s?", r"rerank(?:er|ers|ing)",
             r"idempotent", r"Saga pattern", r"write-ahead log", r"burst credits", r"fuel tank", r"warm pool",
             r"noisy neighbou?r", r"blast radius", r"zero[- ]trust", r"mutating webhook", r"headless Service",
             r"Pod Security (?:Standards|Admission)", r"user-space kernel", r"scheduling profile", r"priority classes",
             r"CPU shares", r"quota window", r"latency jitter", r"I/O wait", r"Direct I/O"]
_CONCEPTS_C = [r"DRA", r"MIG", r"PriorityClass(?:es)?", r"QoS", r"Guaranteed", r"Burstable", r"BestEffort", r"CFS", r"EEVDF",
             r"TTFT", r"TPOT", r"LoRA", r"QLoRA", r"PEFT", r"RAG", r"NetworkPolic(?:y|ies)", r"ServiceAccounts?", r"RBAC",
             r"seccomp", r"AppArmor", r"SELinux", r"mTLS", r"NUMA", r"CPU [Mm]anager", r"Topology Manager", r"SR-IOV",
             r"RDMA", r"NVLink", r"NVSwitch", r"InfiniBand", r"RoCE", r"EFA", r"GPUDirect(?: RDMA| Storage)?", r"conntrack",
             r"[Nn]etfilter", r"PREROUTING", r"FORWARD", r"POSTROUTING", r"DNAT", r"SNAT", r"MTU", r"ndots", r"ENIs?",
             r"PrivateLink", r"PDBs?", r"PodDisruptionBudgets?", r"StatefulSets?", r"PVCs?", r"PersistentVolumes?",
             r"PersistentVolumeClaims?", r"StorageClass(?:es)?", r"EBS", r"EFS", r"FSx(?: for Lustre)?", r"NVMe", r"IOPS",
             r"gp2", r"gp3", r"io2(?: Block Express)?", r"Multi-Attach", r"TokenReview", r"SubjectAccessReview", r"IRSA",
             r"EKS Pod Identity", r"Pod Identity", r"KMS", r"Safetensors", r"GGUF", r"Spot", r"On-Demand", r"WAL",
             r"ResourceFlavors?", r"ClusterQueues?", r"LocalQueues?", r"ResourceQuotas?", r"LimitRanges?", r"Workload API",
             r"PodGroups?", r"InferencePool", r"endpoint picker", r"RuntimeClass", r"OIDC", r"FSDP2?", r"VXLAN",
             r"LeastAllocated", r"MostAllocated", r"NodeResourcesFit", r"ImageLocality", r"BalancedResourceAllocation",
             r"InterPodAffinity", r"NodeUnschedulable", r"NodeName", r"NodePorts", r"TaintToleration", r"NodeAffinity", r"PodTopologySpread", r"VolumeBinding", r"VolumeZone", r"VolumeRestrictions", r"NodeVolumeLimits", r"DynamicResources", r"PrioritySort", r"DefaultPreemption", r"DefaultBinder", r"SchedulingGates", r"PostFilter", r"ENA(?: Express)?", r"SRD", r"XFS", r"ext4"]
_TOOLS = [r"Kueue", r"Volcano", r"KAI(?: Scheduler)?", r"YuniKorn", r"Armada", r"Run:ai", r"JobSets?", r"LeaderWorkerSet",
          r"Kubeflow Trainer", r"TrainJobs?", r"Karpenter", r"Cluster Autoscaler", r"HPA", r"KEDA", r"Knative",
          r"descheduler", r"kube-proxy", r"kube-scheduler", r"kubelet", r"CoreDNS", r"NodeLocal DNSCache", r"Calico",
          r"Cilium", r"VPC CNI", r"iptables", r"IPVS", r"nftables", r"eBPF", r"XDP", r"WireGuard", r"IPsec", r"Istio",
          r"Linkerd", r"gVisor", r"Kata Containers", r"Kata", r"Fargate", r"vLLM", r"KServe", r"SGLang", r"TGI",
          r"NVIDIA NIM", r"llm-d", r"NVIDIA Dynamo", r"Ray Serve", r"KubeRay", r"GPU Operator", r"DCGM(?: exporter)?",
          r"GPU Feature Discovery", r"Node Feature Discovery", r"NCCL", r"Velero", r"OPA Gatekeeper", r"OPA", r"Kyverno",
          r"Falco", r"Trivy", r"Cosign", r"Snyk", r"Prometheus", r"Thanos", r"Fluent Bit", r"Jaeger", r"OpenTelemetry",
          r"SPIFFE(?:/SPIRE)?", r"MCP", r"A2A", r"Gateway API Inference Extension", r"Envoy AI Gateway", r"Kuadrant",
          r"Mountpoint for S3(?: CSI driver)?", r"EBS CSI driver", r"Node Termination Handler", r"Kagent", r"LMCache",
          r"NIXL", r"GuideLLM", r"inference-perf", r"lm-evaluation-harness", r"TrustyAI", r"Ragas", r"garak",
          r"Unsloth", r"DeepSpeed", r"Hugging Face TRL", r"Docling", r"Llama Guard", r"Granite Guardian",
          r"NeMo Guardrails", r"Kubecost", r"Goldilocks", r"StormForge", r"KRR", r"Graviton", r"Capacity Blocks",
          r"Savings Plans", r"Topograph", r"Network Operator", r"agent sandbox"]
def _alt(xs): return "|".join(sorted(xs, key=len, reverse=True))
_KW = re.compile(r"(?<![\w/-])(?:(?P<a>(?i:" + _alt(_ACTIONS) + r"))|(?P<t>" + _alt(_TOOLS) + r")|(?P<c>(?i:" + _alt(_CONCEPTS_I)
                 + r")|" + _alt(_CONCEPTS_C) + r"))(?![\w-])")
_SKIP = {"code", "pre", "a", "h1", "h2", "h3", "h4", "strong", "figcaption", "button", "figure", "mark", "th", "script", "style", "table"}
_LABELS = {"Scenario.", "What the picture shows.", "Going deeper.", "Going deeper, by topic."}


def _norm(w):
    w = w.lower()
    return re.sub(r"(?:es|s|ed|ing|ion|ation)$", "", w) if len(w) > 4 else w


def highlight(h):
    out, depth, seen = [], 0, set()
    for tok in re.split(r"(<[^>]+>)", h):
        if tok.startswith("<"):
            m = re.match(r"<(/?)([a-zA-Z0-9]+)", tok)
            if m:
                name = m.group(2).lower()
                if name in ("h3", "h2") and not m.group(1):
                    seen = set()
                if name in _SKIP and not tok.endswith("/>"):
                    depth += -1 if m.group(1) else 1
            out.append(tok)
            continue
        if tok.strip() in _LABELS:
            seen = set()
        if depth > 0 or not tok.strip():
            out.append(tok)
            continue

        def rep(mm):
            key = _norm(mm.group(0))
            if key in seen:
                return mm.group(0)
            seen.add(key)
            cls = "kw-act" if mm.group("a") else ("kw-tool" if mm.group("t") else "kw")
            return f'<mark class="{cls}">{mm.group(0)}</mark>'
        out.append(_KW.sub(rep, tok))
    return code_blocks("".join(out))


# ---- config snippets: light syntax colouring + key lines (marked with a trailing "#!") ----
def _fmt_line(line, lang):
    key = line.rstrip().endswith("#!")
    if key:
        line = re.sub(r"\s*#!\s*$", "", line)
    code, comment = line, ""
    m = re.search(r"(^|\s)#(?!!)", line)
    if m:
        code, comment = line[:m.start()] + m.group(1), line[m.start() + len(m.group(1)):]
    if lang == "yaml":
        code = re.sub(r"^(\s*(?:- )?)([A-Za-z0-9_.\/-]+)(:)(?=\s|$)", r'\1<span class="tk">\2</span>\3', code)
    html_line = code + (f'<span class="tc">{comment}</span>' if comment else "")
    return f'<span class="ln{" kl" if key else ""}">{html_line or " "}</span>'


def code_blocks(h):
    def rep(m):
        lang, body = m.group(1), m.group(2)
        lines = body.rstrip("\n").split("\n")
        cls = "snippet numbered" if lines and lines[0].startswith("# from ") else "snippet"
        return f'<pre class="{cls}"><code class="language-{lang}">' + "".join(_fmt_line(l, lang) for l in lines) + "</code></pre>"
    return re.sub(r'<pre><code class="language-(\w+)">(.*?)</code></pre>', rep, h, flags=re.S)



# ---- "What the picture shows": one collapsible accordion per item in the picture ----
def _label(node):
    if isinstance(node, Tag) and node.name == "p":
        st = node.find("strong", recursive=False)
        if st is not None and node.contents and node.contents[0] is st:
            return st.get_text().strip()
    return None


# A paragraph that starts with a bold "Step N. Title." opens a collapsible step. The step runs until the next
# step or the next "What the picture shows." / "Going deeper." / "Scenario." label or heading. Consecutive steps
# share one Expand all / Collapse all bar. Every step starts collapsed, like the other accordions.
# Labels that turn the list under them into one accordion item per bullet. "Going deeper, by topic." is the
# per-topic version of "Going deeper.": every bullet is its own item, and the code, tables and pictures that follow
# a bullet are placed inside that item.
_ACC_LABELS = ("What the picture shows.", "Going deeper, by topic.")
_STEP_RE = re.compile(r"^Step\s+(\d+)\.\s*(.*?)\.?$")
_STEP_END = ("What the picture shows.", "Going deeper.", "Going deeper, by topic.", "Scenario.")


def _stepify(soup, root):
    nodes = [n for n in root.children if isinstance(n, Tag)]
    i = 0
    while i < len(nodes):
        lab = _label(nodes[i])
        if not (lab and _STEP_RE.match(lab)):
            i += 1
            continue
        j = i
        while j < len(nodes) and nodes[j].name not in ("h2", "h3") and _label(nodes[j]) not in _STEP_END:
            j += 1
        run = nodes[i:j]
        wrap = soup.new_tag("div", attrs={"class": "acc-region steps"})
        run[0].insert_before(wrap)
        wrap.append(BeautifulSoup('<div class="acc-tools"><button type="button" data-acc="open">Expand all</button>'
                                  '<button type="button" data-acc="close">Collapse all</button></div>', "html.parser"))
        body = None
        for node in run:
            lab = _label(node)
            m = _STEP_RE.match(lab) if lab else None
            node = node.extract()
            if m:
                det = soup.new_tag("details", attrs={"class": "acc step"})
                summ = soup.new_tag("summary")
                badge = soup.new_tag("span", attrs={"class": "acc-num"}); badge.string = m.group(1)
                title = soup.new_tag("span", attrs={"class": "acc-title"}); title.string = m.group(2)
                summ.append(badge); summ.append(title)
                body = soup.new_tag("div", attrs={"class": "acc-body"})
                node.find("strong", recursive=False).extract()
                if node.contents and isinstance(node.contents[0], NavigableString):
                    node.contents[0].replace_with(node.contents[0].lstrip())
                if node.get_text(strip=True):
                    body.append(node)
                det.append(summ); det.append(body)
                wrap.append(det)
            else:
                (body if body is not None else wrap).append(node)
        i = j


def accordionize(h):
    soup = BeautifulSoup(f"<div id='__root'>{h}</div>", "html.parser")
    root = soup.find(id="__root")
    _stepify(soup, root)
    nodes = [n for n in root.children if isinstance(n, Tag)]
    i = 0
    while i < len(nodes):
        region_label = _label(nodes[i])
        if region_label not in _ACC_LABELS:
            i += 1
            continue
        # only the per-topic region keeps a picture inside the item it follows
        attach = ("pre", "blockquote", "table", "div") + (("figure",) if region_label == "Going deeper, by topic." else ())
        j = i + 1
        region = []
        while j < len(nodes) and nodes[j].name not in ("h2", "h3") and _label(nodes[j]) not in ("Going deeper.", "Scenario.", "Going deeper, by topic."):
            region.append(nodes[j]); j += 1
        n_items = sum(len(u.find_all("li", recursive=False)) for u in region if u.name == "ul")
        if n_items >= 2:
            wrap = soup.new_tag("div", attrs={"class": "acc-region"})
            bar = BeautifulSoup('<div class="acc-tools"><button type="button" data-acc="open">Expand all</button>'
                                '<button type="button" data-acc="close">Collapse all</button></div>', "html.parser")
            wrap.append(bar)
            region[0].insert_before(wrap)
            num, last = 0, None
            for node in region:
                node = node.extract()
                if node.name == "ul":
                    for li in node.find_all("li", recursive=False):
                        num += 1
                        det = soup.new_tag("details", attrs={"class": "acc"})
                        summ = soup.new_tag("summary")
                        body = soup.new_tag("div", attrs={"class": "acc-body"})
                        first = li.find(["p"], recursive=False) or li
                        st = first.find("strong", recursive=False)
                        lead = [x for x in first.contents if not (isinstance(x, NavigableString) and not x.strip())]
                        if st is not None and lead and lead[0] is st:
                            title = st.get_text().strip().rstrip(":").strip()
                            st.extract()
                            if first.contents and isinstance(first.contents[0], NavigableString):
                                first.contents[0].replace_with(first.contents[0].lstrip().lstrip(":").lstrip())
                        else:
                            t = li.get_text(" ", strip=True)
                            title = (t[:70] + "…") if len(t) > 70 else t
                        badge = soup.new_tag("span", attrs={"class": "acc-num"}); badge.string = str(num)
                        tt = soup.new_tag("span", attrs={"class": "acc-title"}); tt.string = title
                        summ.append(badge); summ.append(tt)
                        for ch in list(li.contents):
                            body.append(ch.extract())
                        det.append(summ); det.append(body)
                        wrap.append(det)
                        last = body
                elif node.name in attach and last is not None:
                    last.append(node)
                else:
                    wrap.append(node)
                    last = None
        i = j
    # "Going deeper": one collapsible block per section
    nodes = [n for n in root.children if isinstance(n, Tag)]
    i = 0
    while i < len(nodes):
        if _label(nodes[i]) != "Going deeper.":
            i += 1
            continue
        j = i + 1
        while j < len(nodes) and nodes[j].name not in ("h2", "h3") and _label(nodes[j]) not in ("Scenario.",) + _ACC_LABELS:
            j += 1
        first = nodes[i]
        det = soup.new_tag("details", attrs={"class": "acc gd"})
        summ = soup.new_tag("summary")
        tt = soup.new_tag("span", attrs={"class": "acc-title"}); tt.string = "Going deeper"
        n_pts = sum(len(u.find_all("li", recursive=False)) for u in nodes[i + 1:j] if u.name == "ul")
        summ.append(tt)
        if n_pts:
            cnt = soup.new_tag("span", attrs={"class": "acc-count"}); cnt.string = f"{n_pts} points"
            summ.append(cnt)
        body = soup.new_tag("div", attrs={"class": "acc-body"})
        det.append(summ); det.append(body)
        first.insert_before(det)
        first.find("strong", recursive=False).extract()
        if first.get_text(strip=True):
            if first.contents and isinstance(first.contents[0], NavigableString):
                first.contents[0].replace_with(first.contents[0].lstrip())
            body.append(first.extract())
        else:
            first.extract()
        for n in nodes[i + 1:j]:
            body.append(n.extract())
        i = j
    return root.decode_contents()


# ---- site: a home page plus one page per entry ----
KINDS = {  # kind: (content folder, output folder, label)
    "tab": ("deep-dives", "deep-dives", "Deep dive"),
    "design": ("designs", "designs", "Design"),
    "post": ("notes", "notes", "Further research"),
    "appendix": ("appendix", "appendix", "Appendix"),
}
OPEN_KINDS = {"tab"}  # pages shown fully open: no collapsed boxes


# ---- guided paths: a long deep dive or design as stepping stones ----
# page id: one plain question per step, in order. A plain question is a step of one h3 section;
# (question, n) is a step made of the next n h3 sections. An empty list means a roadmap page only, no steps.
GUIDES = {
    "d-scheduler": [
        "Which nodes is the pod even allowed on?",
        "Of the nodes that are left, which one gets the most points?",
        "How do the points from each plugin add up?",
        "Why can a soft rule lose, and how do you make it win?",
    ],
    "d-gpu": [
        "How does Kubernetes find out that a node has GPUs?",
        ("How does a pod end up on the right kind of GPU?", 2),
        "How can a pod describe the exact GPU it needs?",
        "What changes when one server mixes GPUs, or one GPU is cut into slices?",
    ],
    "d-multischeduler": [
        ("What runs inside a scheduler, and what can you change?", 2),
        "How does each pod reach the right scheduler?",
        "How do you start all of a job's pods, or none of them?",
        "How do you keep pods that talk a lot on fast links?",
        ("How do teams share GPUs, and which tool fits?", 5),
    ],
    "d-batch-realtime": [
        "Which nodes does each kind of workload run on?",
        ("When there's no room, who gets bumped, and how does each tier scale?", 2),
        ("Can a batch job slow the API down on CPU?", 2),
        "When memory runs out, which pod gets killed?",
        ("Can a batch job's network or disk traffic hurt the API?", 2),
    ],
    "d-cgroups": [],
    "d-challenges-2": [],
    "d-optimization": [],
    "d-challenges-1": [
        ("Why does a database pod wait forever for its disk?", 3),
        ("How can a disk lose data, slow the app down, or cost more than compute?", 3),
        "Why does a job that only reads files get OOM-killed?",
        ("How do your own jobs and controllers end up fighting your cluster?", 2),
        "Why is the web service slow when the CPU is only 60% busy?",
    ],
    "d-multitenancy": [
        "Which tenants can share a namespace, and which need their own nodes?",
        "How do you keep tenants apart in AWS, the databases, the network and the logs?",
        ("What stops a hacked container from taking over the node?", 2),
        "Who can reach the Kubernetes API, and what are they allowed to do?",
        "How do you encrypt tenant traffic and control where it goes?",
    ],
    "d-stateful": [
        "Why do databases need their own nodes, and what does a StatefulSet add?",
        ("Which disks, backups and network do the databases get?", 2),
        ("How do you spread the replicas and tune the node so queries stay fast?", 3),
        ("How does a database survive losing a zone, and how does EBS count IOPS?", 2),
        ("How does a PVC become a formatted disk, and which disk settings can hurt?", 3),
    ],
    "d-pod-networking": [
        ("Where does a pod's IP come from, and why is there a pod limit per node?", 2),
        ("How does a packet reach another pod, or a pod behind a Service?", 3),
        "How do you give one pod its own firewall, and who enforces NetworkPolicies?",
        ("Where in the kernel do Services and policies actually happen?", 2),
        "When is Cilium better than Calico, and can it replace kube-proxy?",
    ],
    "d-networking": [
        ("What sets up a pod's network, and what can a NetworkPolicy block?", 2),
        ("How do GPUs on different nodes talk fast enough for training?", 3),
        "How do you keep one job's pods close together?",
        "What has to stay in one zone, and what does a crossing cost?",
        ("What has to cross to another Region, and what must already be there?", 2),
    ],
    "d-security": [
        ("Where can an attacker get in, and how do you lock down the build?", 2),
        "How do you limit what a running container can do, and watch it?",
        "What stops a hacked pod from reaching the rest of the cluster?",
        "How do you keep Secrets from anyone who can read the cluster?",
        "How does a pod reach AWS without keys, and how is the model endpoint protected?",
    ],
    "d-storage-basics": [],
    "d-ai-path": [
        "Which step of the data path got slower, and which can Kubernetes see?",
        "Which of a job's pods must share a server, and which the fast network?",
        "How do you keep a pod's GPU and NIC close together inside one server?",
        "What must the pod and the node provide so NCCL uses EFA, InfiniBand or RoCE?",
        ("Where are the hardware numbers, the arithmetic and the full lists?", 6, "Appendices: numbers and details"),
    ],
    "d-data-path": [
        "Which storage can feed many training pods, and how does it reach them?",
        "Why is a new pod that serves a heavy model slow to become ready?",
        ("Where are the storage numbers, the measured loads and the arithmetic?", 7, "Appendices: numbers and details"),
    ],
    "d-ai-recipes": [
        "How big is a fine-tuning job, and how do you run it on Kubernetes?",
        "What do four real jobs look like as manifests, and where is each field explained?",
        "When a job is slow, stuck or costly, where do you look first?",
        ("Where are the fine-tuning figures, the Trainer fields and the extra symptoms?", 3, "Appendices: figures and details"),
    ],
    "d-data-platforms": [
        ("Which tools run as pods on your cluster, and what do the engines create?", 2),
        ("What starts the pipeline's pods, and how many consumers can read a topic?", 2),
        ("Which part of a table must your pods reach, and how do they read a warehouse?", 2),
        ("How does a pod reach a managed service, and how does the data reach the GPUs?", 2),
        ("Where are the tool-by-tool answers, the prices and the details?", 8, "Appendices: tools, prices and details"),
    ],
    "design-sandboxing": [
        ("What must a sandbox never let out, and which parts make up the platform?", 3),
        ("Which wall goes around untrusted code, and where does the pod run?", 2),
        "How does a session get a ready sandbox in about a second?",
        ("How does a sandbox reach the outside, use secrets and tools, and move files?", 4),
        ("How do you stop abuse, see what a session did, and roll the platform out?", 4),
    ],
    "design-multicluster": [
        ("What must one platform do, and how are its clusters cut?", 3),
        ("Who decides where a job runs, and how do teams share the GPUs?", 2),
        ("How does a job reach the right cluster, and the right GPUs inside it?", 2),
        ("Where does the capacity come from, and how are tenants kept apart?", 2),
        ("How do you see who is starved, survive failures, and roll it out?", 3),
    ],
    "design-networking": [
        ("What must the network do, and which layer owns each job?", 2),
        ("Where do addresses come from, and how does every network join one core?", 2),
        ("Which CNI does each cluster run, and how do services call each other?", 2),
        ("How does a request reach a healthy pod, and what blocks the paths that must fail?", 2),
        ("How do names resolve everywhere, what does traffic cost, and how is it rolled out?", 4),
    ],
    "design-scaling-rl": [
        ("What changes when a small RL run gets big, and what does each axis break first?", 2),
        ("How do you pick the recipe and climb to the big run without wasting the budget?", 2),
        ("Where does a step's time go, and how do you stop the slowest answers holding it up?", 2),
        ("How do weights, probabilities and rewards keep up with a much larger model?", 3),
        ("How does a run stay healthy for thousands of steps, survive failures, and get rolled out?", 3),
    ],
    "design-long-horizon": [
        ("Why does one pass/fail at the end teach a long task so little?", 2),
        ("How is a long run stored, and how does each turn get its own credit?", 2),
        ("How do branches and extra rewards add signal without being gamed?", 2),
        ("How does the model keep finding solutions, and how do you know a success is real?", 2),
        ("How do you handle long contexts, run the services, measure progress and roll it out?", 4),
    ],
    "design-engine-comparison": [
        ("Why did two comparisons disagree, and how does one profile run every engine?", 2),
        ("How do you know the engines serve the same model, with the same quality?", 2),
        ("Which traffic is each engine tested on, and how much tuning does each get?", 2),
        ("How do you read results at the SLO, and tell a real win from noise?", 2),
        ("What counts besides speed, and how does a result become a decision?", 4),
    ],
}
STONE_COLOURS = ["#dbe6fd", "#fdf0dc", "#d7f0ec", "#fbe1e6", "#ece4fb", "#e4f3d8"]
_NUM_WORDS = {1: "one", 2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight"}


def _steps_of(guide):
    """[(question, number of h3 sections, step title or None)] for a GUIDES entry.
    The title is only needed when the first section's heading doesn't name the whole step."""
    return [(g, 1, None) if isinstance(g, str) else (tuple(g) + (None,))[:3] for g in guide]


def _path_urls(e, n):
    stem = e["url"][:-5]
    return f"{stem}-path.html", [f"{stem}-step-{k + 1}.html" for k in range(n)]


def guide_banner(e):
    if e["meta"]["id"] not in GUIDES:
        return ""
    n = len(GUIDES[e["meta"]["id"]])
    hub, _ = _path_urls(e, n)
    if not n:
        return (f'<p class="guide-banner"><a href="{hub}">Want the big picture first? See the roadmap &rarr;</a>'
                f'<span>The whole page in a few pictures, before the details.</span></p>')
    return (f'<p class="guide-banner"><a href="{hub}">Long page? Take it in {n} steps instead &rarr;</a>'
            f'<span>Same content, one step per page, with a map that shows where you are.</span></p>')


def _words(h):
    return len(html.unescape(re.sub(r"<[^>]+>", " ", h)).split())


def _topics(n, sep=" · "):
    """"12 topics · " for the step boxes, nothing when a step has no sub-topics"""
    return f"{n} topic{'s' if n != 1 else ''}{sep}" if n else ""


def _stairs(steps, current=None, what="deep dive"):
    """Hand-drawn style stairs: one box per step, climbing to the right. Each box links to its step."""
    n = len(steps)
    w, h, dx, dy = 300, 62, 170, 70
    W, H = dx * (n - 1) + w + 20, dy * (n - 1) + h + 20
    out = [f'<svg class="stairs" viewBox="0 0 {W} {H}" role="group" aria-label="The steps of this {what}">']
    for k, s in enumerate(steps):
        x, y = 10 + dx * k, 10 + dy * (n - 1 - k)
        here = ' here' if k == current else ''
        out.append(f'<a href="{s["url"]}" class="stone{here}" aria-label="Step {k + 1}: {html.escape(s["title"])}">'
                   f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{STONE_COLOURS[k % len(STONE_COLOURS)]}"/>'
                   f'<text class="sn" x="{x + 14}" y="{y + 40}">{k + 1}</text>'
                   f'<text class="st" x="{x + 42}" y="{y + 27}">{html.escape(s["short"])}</text>'
                   f'<text class="ss" x="{x + 42}" y="{y + 48}">{_topics(s["topics"])}{s["mins"]} min</text></a>')
    out.append("</svg>")
    return "".join(out)


def guided_path(e, questions, render, rail, target, where, site_title, broken):
    meta, h = e["meta"], e["html"]
    what = KINDS[e["kind"]][2]  # "Deep dive" or "Design"
    plan = _steps_of(questions)
    questions = [q for q, _, _ in plan]
    cuts = [m.start() for m in re.finditer(r"<h3 ", h)]
    assert not plan or sum(n for _, n, _ in plan) == len(cuts), (meta["id"], len(cuts), [n for _, n, _ in plan])
    starts, at = [], 0
    for _, n, _ in plan:
        starts.append(cuts[at]); at += n
    intro = h[:cuts[0]] if cuts else ""
    chunks = [h[a:b] for a, b in zip(starts, starts[1:] + [len(h)])]
    hub, urls = _path_urls(e, len(chunks))
    owner = {}
    for k, c in enumerate(chunks):
        for i in re.findall(r'\sid="([^"]+)"', c):
            owner[i] = urls[k]

    def fix(c):
        def rep(m):
            i = m.group(1)
            if i in owner:
                return f'href="{owner[i]}#{i}"'
            if i in where:
                return f'href="{target[i]}"'
            broken.append((hub, i))
            return m.group(0)
        return re.sub(r'href="#([^"]+)"', rep, c)

    steps = []
    for k, c in enumerate(chunks):
        title = plan[k][2] or re.sub(r"<[^>]+>", "", re.search(r"<h3 [^>]*>(.*?)</h3>", c, re.S).group(1)).strip()
        short = re.sub(r"^Phase \d+:\s*", "", title)
        short = short[:1].upper() + short[1:]
        steps.append(dict(title=title, short=short if len(short) <= 32 else short[:31] + "…", url=urls[k], q=questions[k],
                          mins=max(1, round(_words(c) / 200)), html=fix(c),
                          # a step of several sections lists its sections too, so they can be found
                          subs=re.findall(r'<h[34] id="([^"]+)">(.*?)</h[34]>' if plan[k][1] > 1 else r'<h4 id="([^"]+)">(.*?)</h4>', c)))
        steps[-1]["topics"] = len(steps[-1]["subs"])
    total = sum(s["mins"] for s in steps)
    title = html.escape(meta["title"])
    rail_toc = '<ol class="rail-toc">' + "".join(f'<li><a href="{s["url"]}">{k + 1}. {html.escape(s["short"])}</a></li>'
                                              for k, s in enumerate(steps)) + "</ol>"

    def write(url, page_title, main_html):
        (ROOT / url).write_text(render(dict(page_title=f"{page_title} · {site_title}", base='<base href="../">',
                                            description=html.escape(meta.get("summary", "")), rail=rail(e, rail_toc),
                                            brand=site_title, main=main_html, script="")), encoding="utf-8")

    # the stepping-stone page
    cards = "".join(
        f'<li><a class="stone-card" href="{s["url"]}" style="--stone:{STONE_COLOURS[k % len(STONE_COLOURS)]}">'
        f'<span class="sc-num">Step {k + 1}</span><span class="sc-title">{html.escape(s["title"])}</span>'
        f'<span class="sc-q">{html.escape(s["q"])}</span>'
        f'<span class="sc-meta">{_topics(s["topics"])}about {s["mins"]} min'
        + (' · <b>start here</b>' if k == 0 else '') + '</span></a></li>' for k, s in enumerate(steps))
    # an optional hand-written roadmap: the whole story in pictures, with a link to the step that has the details
    roadmap, n_pics = "", 0
    rp = ROOT / "content" / "guides" / f"{meta['id']}.html"
    if rp.exists():
        roadmap = rp.read_text(encoding="utf-8")
        n_pics = roadmap.count('class="ill-fig"')
        for k, s in enumerate(steps):
            roadmap = roadmap.replace("{{step%d}}" % (k + 1),
                                      f'<p class="ill-more"><a href="{s["url"]}">The details are in Step {k + 1}: {html.escape(s["short"])} →</a></p>')
        assert "{{step" not in roadmap, "roadmap points at a step that doesn't exist"
        roadmap = f'<div class="ill">{fix(roadmap)}</div>'
    story = f'This page tells the whole story in {_NUM_WORDS.get(n_pics, n_pics)} pictures. ' if roadmap else ''
    if steps:
        tag = f"{what} {e['num']} · the roadmap · {len(steps)} steps · about {total} min in all"
        more = "When you want the details, each step is its own short page, and every page shows where you are on the path."
        tail = f"""
  <h2 class="ill-h guide-steps-h" id="{meta['id']}-steps">Now take it step by step</h2>
  <ol class="stone-cards">{cards}</ol>
  <p class="guide-alt">Prefer one long page? <a href="{e['url']}">Read the whole {what.lower()} on one page</a>.</p>"""
    else:
        tag = f"{what} {e['num']} · the roadmap"
        more = f"The {what.lower()} itself is short, so the details are all on one page."
        tail = f'\n  <p class="guide-alt">Ready for the details? <a href="{e["url"]}">Read the whole {what.lower()}</a>.</p>'
    write(hub, f"{meta['title']}: the path", f"""
<article class="entry {e['kind']} guided" aria-labelledby="{meta['id']}-path-h">
  <header class="entry-head">
    <a class="home" href="index.html">← {site_title}</a>
    <span class="tag">{tag}</span>
    <h1 id="{meta['id']}-path-h">{title}</h1>
  </header>
  {f'''<div class="guide-hub">
    <div class="prose guide-intro">{fix(intro)}<p>{story}{more}</p></div>
    {_stairs(steps, what=what.lower())}
  </div>''' if steps else f'<div class="prose guide-intro">{fix(intro)}<p>{story}{more}</p></div>'}
  {roadmap}{tail}
</article>""")

    # one page per step
    for k, s in enumerate(steps):
        bar = "".join(
            f'<li class="{"here" if j == k else "done" if j < k else ""}"><a href="{t["url"]}"'
            + (' aria-current="page"' if j == k else '') + f'><span class="pb-n">{j + 1}</span>{html.escape(t["short"])}'
            + ('<span class="pb-here">You are here</span>' if j == k else '') + '</a></li>' for j, t in enumerate(steps))
        topics = ""
        if s["subs"]:
            topics = ('<details class="step-topics"><summary>' + f'{len(s["subs"])} topics in this step</summary><ol>'
                      + "".join(f'<li><a href="{s["url"]}#{i}">{re.sub("<[^>]+>", "", t)}</a></li>' for i, t in s["subs"])
                      + "</ol></details>")
        # a step with its own title keeps its first heading, since the title doesn't name that section
        body = s["html"] if plan[k][2] else re.sub(r"<h3 [^>]*>.*?</h3>", "", s["html"], count=1, flags=re.S)
        prev_l = (f'<a class="prev" href="{steps[k - 1]["url"]}">← Step {k}: {html.escape(steps[k - 1]["short"])}</a>' if k
                  else f'<a class="prev" href="{hub}">← The path</a>')
        next_l = (f'<a class="next" href="{steps[k + 1]["url"]}">Step {k + 2}: {html.escape(steps[k + 1]["short"])} →</a>'
                  if k + 1 < len(steps) else f'<a class="next" href="{hub}">Done. Back to the path →</a>')
        h3id = f"{meta['id']}-step-{k + 1}" if plan[k][2] else re.search(r'<h3 id="([^"]+)"', s["html"]).group(1)
        write(s["url"], f"Step {k + 1}: {s['title']}", f"""
<article class="entry {e['kind']} guided" aria-labelledby="{h3id}">
  <header class="entry-head">
    <a class="home" href="{hub}">← {title}: the path</a>
    <span class="tag">{what} {e['num']} · Step {k + 1} of {len(steps)} · about {s['mins']} min</span>
    <h1 id="{h3id}">{html.escape(s['title'])}</h1>
    <p class="step-q">{html.escape(s['q'])}</p>
  </header>
  <nav class="path-bar" aria-label="Steps in this {what.lower()}"><ol>{bar}</ol></nav>
  <div class="read-grid">
    <div class="read-main">
      {topics}
      <div class="prose">{body}</div>
    </div>
    <aside class="companion" aria-label="Reading progress and key terms"></aside>
  </div>
  <nav class="pager" aria-label="Steps">{prev_l}{next_l}</nav>
</article>""")


def _first_sentence(h, meta=None):
    if meta and meta.get("summary"):
        return meta["summary"]
    for m in re.finditer(r"<p>(.*?)</p>", h, re.S):
        p = re.sub(r"^\s*<strong>[^<]*</strong>", "", m.group(1))  # skip a bold label like "Scenario."
        t = html.unescape(re.sub(r"<[^>]+>", "", p)).strip()
        if len(t) < 25:
            continue
        s = re.match(r"(.+?[.!?])(\s|$)", t)
        return (s.group(1) if s else t)[:220]
    return ""


def main():
    intro_meta, intro_html = read_md(ROOT / "content" / "00-intro.md", open_layout=True)
    entries = []
    for kind, (src, out, _) in KINDS.items():
        for p in sorted((ROOT / "content" / src).glob("*.md")):
            meta, h = read_md(p, open_layout=kind in OPEN_KINDS)
            entries.append(dict(kind=kind, path=p, meta=meta, html=h, url=f"{out}/{p.stem}.html"))

    # where every anchor lives, so links between pages (and old one-page links) keep working
    where = {}
    for e in entries:
        where.setdefault(e["meta"]["id"], e["url"])
        for i in re.findall(r'\sid="([^"]+)"', e["html"]):
            where.setdefault(i, e["url"])
    entry_ids = {e["meta"]["id"] for e in entries}
    target = {i: (u if i in entry_ids else f"{u}#{i}") for i, u in where.items()}
    broken = []

    def fix_links(h, own_url):
        own = set(re.findall(r'\sid="([^"]+)"', h))
        def rep(m):
            i = m.group(1)
            if i in own:
                return f'href="{own_url}#{i}"'
            if i in where:
                return f'href="{target[i]}"'
            broken.append((own_url, i))
            return m.group(0)
        return re.sub(r'href="#([^"]+)"', rep, h)

    counters = {k: 0 for k in KINDS}
    for e in entries:
        counters[e["kind"]] += 1
        e["num"] = f'{counters[e["kind"]]:02d}'
        if e["kind"] == "design":  # keep the design's own number (ds40 stays 40) when some designs live elsewhere
            e["num"] = e["path"].stem[2:4]
        e["n_sec"] = len(re.findall(r"<h3 ", e["html"]))

    def rail(current=None, current_toc=""):
        groups = {"tab": [], "design": [], "post": [], "appendix": []}
        for e in entries:
            cls = {"tab": "", "design": "design", "post": "notes", "appendix": "notes"}[e["kind"]]
            num = f'<b>{e["num"]}</b> ' if e["kind"] in ("tab", "design") else ""
            cur = ' class="current" aria-current="page"' if e is current else ""
            sub = current_toc if e is current else ""
            groups[e["kind"]].append(f'<li class="{cls}"><a href="{e["url"]}"{cur}>{num}{html.escape(e["meta"]["short"])}</a>{sub}</li>')
        return "\n".join(f'<h3>{t}</h3><ul>{"".join(groups[k])}</ul>' for k, t in
                         (("tab", "Deep dives"), ("design", "Designs"), ("post", "Further research"), ("appendix", "Appendix")) if groups[k])

    page_tpl = (ROOT / "template.html").read_text(encoding="utf-8")
    site_title = html.escape(intro_meta["title"])

    def render(values):
        page = page_tpl
        for k, v in values.items():
            page = page.replace("{{" + k + "}}", str(v))
        return page

    # one page per entry
    for idx, e in enumerate(entries):
        kind, meta = e["kind"], e["meta"]
        label = KINDS[kind][2]
        tag = f"{label} {e['num']} · {e['n_sec']} section" + ("s" if e["n_sec"] != 1 else "") if kind in ("tab", "design") else label
        body = fix_links(e["html"], e["url"])
        same = [x for x in entries if x["kind"] == kind]
        k = same.index(e)
        prev_l = f'<a class="prev" href="{same[k-1]["url"]}">← {html.escape(same[k-1]["meta"]["short"])}</a>' if k else '<span></span>'
        next_l = f'<a class="next" href="{same[k+1]["url"]}">{html.escape(same[k+1]["meta"]["short"])} →</a>' if k + 1 < len(same) else '<span></span>'
        h3s = re.findall(r'<h3 id="([^"]+)">(.*?)</h3>', body)
        rail_toc = ("<ol class=\"rail-toc\">" + "".join(f'<li><a href="{e["url"]}#{i}">{re.sub("<[^>]+>", "", t)}</a></li>' for i, t in h3s) + "</ol>") if len(h3s) > 1 else ""
        main_html = f"""
<article class="entry {kind}{' open-layout' if kind in OPEN_KINDS else ''}" id="{meta['id']}" aria-labelledby="{meta['id']}-h">
  <header class="entry-head">
    <a class="home" href="index.html">← {site_title}</a>
    <span class="tag">{tag}</span>
    <h1 id="{meta['id']}-h">{html.escape(meta['title'])}</h1>
  </header>
  <div class="read-grid">
    <div class="read-main">
      {guide_banner(e)}{toc(body, e['url'])}
      <div class="prose">{body}</div>
    </div>
    <aside class="companion" aria-label="Reading progress and key terms"></aside>
  </div>
  <nav class="pager" aria-label="More {label.lower()}s">{prev_l}{next_l}</nav>
</article>"""
        out = ROOT / e["url"]
        out.parent.mkdir(exist_ok=True)
        out.write_text(render(dict(page_title=f"{html.escape(meta['title'])} · {site_title}", base='<base href="../">',
                                   description=html.escape(_first_sentence(e["html"], meta)), rail=rail(e, rail_toc),
                                   brand=site_title, main=main_html, script="")), encoding="utf-8")

    # guided paths: a long deep dive also gets a stepping-stone page plus one page per step
    for e in entries:
        if e["meta"]["id"] in GUIDES:
            guided_path(e, GUIDES[e["meta"]["id"]], render, rail, target, where, site_title, broken)

    # home page: intro plus a card for every entry; old one-page links (#d-gpu, #d02-3 ...) are sent on to their page
    cards = {}
    for e in entries:
        num = f'<span class="cnum">{e["num"]}</span>' if e["kind"] in ("tab", "design") else ""
        info = f'{e["n_sec"]} sections' if e["kind"] in ("tab", "design") else KINDS[e["kind"]][2]
        cards.setdefault(e["kind"], []).append(
            f'<li><a class="card" href="{e["url"]}">{num}<span class="ct">{html.escape(e["meta"]["title"])}</span>'
            f'<span class="cd">{html.escape(_first_sentence(e["html"], e["meta"]))}</span><span class="cm">{info}</span></a></li>')
    groups = "".join(f'<section class="part" id="{gid}"><h2>{t}</h2><ul class="cards">{"".join(cards.get(k, []))}</ul></section>'
                     for k, gid, t in (("tab", "deep-dives", "Deep dives"), ("design", "designs", "Designs"),
                                       ("post", "further-research", "Further research"), ("appendix", "appendix", "Appendix")) if cards.get(k))
    byline = ""
    if intro_meta.get("author"):
        byline = f'<p class="byline">By {html.escape(intro_meta["author"])}</p>'
    n_diagrams = sum(e["html"].count('class="diagram"') for e in entries)
    home = f"""
<header class="hero" id="top">
  <h1>{site_title}</h1>
  <p class="sub">{html.escape(intro_meta['subtitle'])}</p>
  {byline}
  <div class="prose">{intro_html}</div>
  <ul class="stats"><li>{counters['tab']} deep dives</li><li>{counters['design']} designs</li><li>{n_diagrams} diagrams</li><li>Diagrams drawn in draw.io</li></ul>
</header>
{groups}"""
    import json
    redirect = ("<script>(function(){var m=" + json.dumps(target, separators=(",", ":")) +
                ";function go(){var h=decodeURIComponent(location.hash.slice(1));if(h&&!document.getElementById(h)&&m[h]){"
                "location.replace(m[h]);}}go();window.addEventListener('hashchange',go);})();</script>")
    (ROOT / "index.html").write_text(render(dict(page_title=site_title, base="", description=html.escape(intro_meta["subtitle"]),
                                                 rail=rail(), brand=site_title, main=home, script=redirect)), encoding="utf-8")
    for u, i in broken:
        print(f"  broken link in {u}: #{i}")
    print(f"site written: index.html + {len(entries)} pages ({counters}), {n_diagrams} diagrams, {len(broken)} broken links")


if __name__ == "__main__":
    main()

"""One in-memory edit engine for individual and batched YAML changes."""
from netbird_compare import indexed
from netbird_store import parse, render, sections, yaml

KINDS = {
    "group": ("netbird_groups", "access_control/groups.yml"),
    "policy": ("netbird_policies", "access_control/policies.yml"),
    "network": ("netbird_networks", "networks.yml"),
    "zone": ("netbird_dns_zones", "dns/zones.yml"),
    "resolver": ("netbird_dns_nameserver_groups", "dns/nameservers.yml"),
}
CHILDREN = {"resource": ("network", "resources"), "record": ("zone", "records"),
            "rule": ("policy", "rules")}


def edit(snapshot, operations):
    if not isinstance(operations, list) or not operations:
        raise ValueError("Expected a nonempty list of edits")
    paths = sections(snapshot)[1]
    docs = {}
    original_rows = {}

    def rows(kind):
        section, default = KINDS[kind]
        path = paths.get(section, default)
        if path not in docs:
            docs[path] = parse(snapshot.get(path, "{}")) or {}
        items = docs[path].setdefault(section, [])
        if not isinstance(items, list):
            raise ValueError(f"Expected a list for {section}")
        if id(items) not in original_rows:
            # Keep source lists alive and snapshot their order before any
            # operation can replace a child list or mutate it in place.
            original_rows[id(items)] = (items, items.copy())
            for row in items:
                if isinstance(row, dict):
                    for child in row.values():
                        if isinstance(child, list):
                            original_rows[id(child)] = (child, child.copy())
        return items

    for op in operations:
        if not isinstance(op, dict) or set(op) - {"kind", "name", "parent", "set", "remove", "from_zone", "match"}:
            raise ValueError("Invalid edit keys")
        kind, name = op["kind"], op["name"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Supply an object name")
        if kind in CHILDREN:
            parent, field = CHILDREN[kind]
            owner = indexed(rows(parent))[op["parent"]]
            if owner.get("state") == "absent":
                raise ValueError("Parent marked absent")
            items = owner.setdefault(field, [])
        elif kind in KINDS and not op.get("parent"):
            items = rows(kind)
        else:
            raise ValueError("Invalid kind or parent")
        remove = op.get("remove", False)
        data = op.get("set", {})
        selector = op.get("match", {})
        if not isinstance(selector, dict) or (selector and kind != "record"):
            raise ValueError("Use match only for DNS records")
        if (not isinstance(remove, bool) or not isinstance(data, dict) or
                {"name", "state", "id"} & (data.keys() | selector.keys())):
            raise ValueError("Invalid edit fields")
        if "from_zone" in op:
            if kind != "resolver" or "groups" in data:
                raise ValueError("Use from_zone on a resolver without groups")
            zone = indexed(rows("zone"))[op["from_zone"]]
            groups = zone["distribution_groups"]
            if zone.get("state") == "absent" or not isinstance(groups, list) or not groups:
                raise ValueError("Invalid source zone")
            data = dict(data, groups=groups.copy())
        if kind == "record":
            hits = [x for x in items if x["name"] == name and
                    all(x.get(k) == v for k, v in selector.items())]
            if len(hits) > 1:
                raise ValueError("Ambiguous record. Supply match fields")
            item = hits[0] if hits else None
        else:
            item = indexed(items).get(name)
        if remove:
            if item is None or data:
                raise ValueError("Remove needs an existing item and no set fields")
            if kind in CHILDREN:
                items.remove(item)
            else:
                item["state"] = "absent"
            continue
        if not data and kind != "group":
            raise ValueError("Supply fields to set")
        if item is None:
            item = dict(selector, name=name)
            items.append(item)
        if kind == "record" and not {"type", "content"} <= (item.keys() | data.keys()):
            raise ValueError("A DNS record requires type and content")
        item.update(data)
        if kind not in CHILDREN:
            item["state"] = "present"
    result = snapshot.copy()
    for path, doc in docs.items():
        text = snapshot.get(path, "")
        before = parse(text) if text else None
        if not same(before, doc):
            result[path] = render_edit(text, before, doc, original_rows)
    sections(result)
    return result


def same(a, b):
    """Compare YAML values without equating true, 1 and 1.0."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b))
    return a == b


def render_edit(text, before, after, original_rows):
    """Patch source spans so unrelated YAML stays byte-for-byte intact."""
    if not yaml or not text:
        return render(after)
    newline = "\r\n" if "\r\n" in text else "\n"
    patches = []

    def last(node):
        # Block collection marks include following blank lines and comments.
        while node.id != "scalar" and not node.flow_style and node.value:
            node = node.value[-1][1] if node.id == "mapping" else node.value[-1]
        return node

    def line_end(node):
        stop = last(node).end_mark.index
        if stop and text[stop - 1] == "\n":
            return stop
        pos = text.find("\n", stop)
        return len(text) if pos < 0 else pos + 1

    def append(node, extra):
        pos = line_end(node)
        indent = " " * node.start_mark.column
        block = yaml.safe_dump(extra, sort_keys=False, allow_unicode=True)
        block = newline.join(indent + line for line in block.split("\n")[:-1])
        # At EOF a new line break would change the value of an unchanged
        # literal or folded scalar. Strip that break in its YAML header.
        leaf = last(node)
        if (pos == len(text) and not text.endswith("\n") and leaf.id == "scalar"
                and leaf.style in ("|", ">") and leaf.value and not leaf.value.endswith("\n")
                and not any(stop == pos for _start, stop, _replacement in patches)):
            marker = next(t.start_mark.index for t in reversed(tokens) if isinstance(t, yaml.ScalarToken))
            header = text[marker:].splitlines()[0].split()[0]
            if "-" not in header:
                patches.append((marker, marker + len(header), header.replace("+", "") + "-"))
        block = block + newline if text[:pos].endswith("\n") else newline + block
        patches.append((pos, pos, block))

    def visit(node, old, new):
        if same(old, new):
            return
        if node.id == "mapping" and isinstance(new, dict) and old.keys() <= new.keys():
            extra = {k: v for k, v in new.items() if k not in old}
            if not node.flow_style or not extra:
                for key, value in node.value:
                    visit(value, old[key.value], new[key.value])
                if extra:
                    append(node, extra)
                return
        if node.id == "sequence" and new and id(new) in original_rows:
            original = original_rows[id(new)][1]
            if len(original) == len(new) and all(a is b for a, b in zip(original, new)):
                for child, a, b in zip(node.value, old, new):
                    visit(child, a, b)
                return
        if node.id == "sequence" and not node.flow_style and new and id(new) in original_rows:
            # Match by identity even when duplicate DNS names or removals shift indices.
            original = original_rows[id(new)][1]
            kept = {id(row) for row in new}
            count = 0
            # A dash may be on its own line before the mapping's first key.
            markers = [t.start_mark.index for t in tokens if isinstance(t, yaml.BlockEntryToken)
                       and t.start_mark.column == node.start_mark.column
                       and node.start_mark.index <= t.start_mark.index < node.end_mark.index]
            if len(markers) != len(original):
                raise ValueError("Could not locate YAML list entries safely")
            for marker, child, value, row in zip(markers, node.value, old, original):
                if id(row) in kept:
                    visit(child, value, row)
                    count += 1
                else:
                    start = text.rfind("\n", 0, marker) + 1
                    patches.append((start, line_end(child), ""))
            if count < len(new):
                append(node, new[count:])
            return
        # A replaced value or resized flow collection occupies a single span.
        style = node.style if node.id == "scalar" and isinstance(new, str) else None
        if isinstance(new, str) and "\n" in new:
            style = '"'
        value = yaml.safe_dump(new, default_flow_style=True, sort_keys=False, width=10**9,
                               default_style=style if style in ("'", '"') else None,
                               allow_unicode=True).removesuffix("...\n").rstrip("\n")
        # An indentless block sequence cannot be replaced by a flow value
        # at the same column as the enclosing key.
        if node.id == "sequence" and not node.flow_style:
            value = "  " + value
        stop = last(node).end_mark.index
        if stop == node.start_mark.index:
            value = " " + value
        elif text[:stop].endswith("\n"):
            value += "\n"
        patches.append((node.start_mark.index, stop, value.replace("\n", newline)))

    tokens = list(yaml.scan(text))
    if any(isinstance(token, yaml.AliasToken) for token in tokens):
        raise ValueError("Expand YAML aliases before editing this file")
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    if before is None:
        # A comment-only file has no mapping to extend.
        if root is None or root.start_mark.index == root.end_mark.index:
            block = yaml.safe_dump(after, sort_keys=False, explicit_start=root is None)
            pos = len(text) if root is None else root.start_mark.index
            prefix = "" if text[:pos].endswith("\n") else newline
            patches.append((pos, pos, prefix + block.replace("\n", newline)))
        else:
            raise ValueError("Expected a YAML mapping before editing")
    else:
        visit(root, before, after)
    parts, cursor = [], 0
    for start, stop, value in sorted(patches, key=lambda patch: patch[0]):
        if start < cursor:
            raise ValueError("Overlapping YAML edits")
        parts.append(text[cursor:start])
        parts.append(value)
        cursor = stop
    result = "".join(parts) + text[cursor:]
    if not same(parse(result), after):
        raise ValueError("Could not preserve YAML formatting safely")
    return result

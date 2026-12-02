"""Pure manifest comparison. No storage, HTTP or UI dependencies."""
from collections import defaultdict

from .policy import MAX_ENTRIES, Problem, fold, project_parts


def prefixes(path):
    names = path.split("/")
    return ["/".join(names[:i]) for i in range(1, len(names) + 1)]


def portable_index(files, folders, blocked):
    index = defaultdict(set)
    for path in (*files, *folders, *blocked):
        for prefix in prefixes(path):
            index[fold(prefix)].add(prefix)
    return index


def obstructed(path, index, files, folders, blocked):
    ancestry = prefixes(path)
    return (
        any(index[fold(prefix)] - {prefix} for prefix in ancestry)
        or any(prefix in blocked for prefix in ancestry)
        or any(prefix in files for prefix in ancestry[:-1])
        or path in folders
    )


def compare(left, right, baseline, selection, mode):
    """Compare a selection against the last verified common hash of each file."""
    if not selection:
        raise Problem(400, "Select at least one file or folder.")
    for path in selection:
        project_parts(path)
    local, peer = left["files"], right["files"]
    local_dirs, peer_dirs = set(left["folders"]), set(right["folders"])
    local_dirs.update(parent for path in local for parent in prefixes(path)[:-1])
    peer_dirs.update(parent for path in peer for parent in prefixes(path)[:-1])
    local_block, peer_block = set(left["blocked"]), set(right["blocked"])
    local_index = portable_index(local, local_dirs, local_block)
    peer_index = portable_index(peer, peer_dirs, peer_block)
    selected = set(selection)
    paths = sorted(path for path in (local.keys() | peer.keys()) if selected.intersection(prefixes(path)))
    if len(paths) > MAX_ENTRIES:
        raise Problem(413, "Selection is too large.")
    rows = []
    for path in paths:
        a = local.get(path, {}).get("sha")
        b = peer.get(path, {}).get("sha")
        base = baseline.get(path)
        choices = []
        if (obstructed(path, local_index, local, local_dirs, local_block)
                or obstructed(path, peer_index, peer, peer_dirs, peer_block)):
            status, note = "blocked", "Path type, exclusion, or Windows name collision."
        elif a == b:
            status, note = "equal", "Same content on both sides."
        elif a is None or b is None:
            available = "push" if a else "pull"
            if base is not None:
                status, note = "conflict", "One side is missing a previously synced file."
                choices = [available]
            elif mode in ("both", available):
                status, note = available, "New file."
            else:
                status, note = "skip", "New file is outside the selected direction."
        elif base is None or (a != base and b != base):
            status, note = "conflict", "Different contents without a baseline." if base is None else "Both sides changed."
            choices = ["push", "pull"]
        else:
            direction = "pull" if a == base else "push"
            if mode in ("both", direction):
                status, note = direction, "Only the source changed."
            else:
                status, note = "conflict", "The destination changed since the last sync."
                choices = ["push", "pull"]
        if status == "conflict" and mode != "both":
            choices = [choice for choice in choices if choice == mode]
            if not choices:
                status, note = "skip", "Restoring the missing file requires the opposite direction."
        rows.append({"path": path, "local": a, "peer": b, "status": status, "note": note, "choices": choices})
    return rows

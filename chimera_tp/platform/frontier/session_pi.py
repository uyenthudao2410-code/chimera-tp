"""Finite multiparty session projection and exhaustive asynchronous FIFO model checking."""

from collections import deque


def _name(v):
    if not isinstance(v, str) or not 0 < len(v) <= 96:
        raise ValueError("invalid session label")
    return v


def project(roles, traces):
    if not 2 <= len(roles) <= 6 or len(set(roles)) != len(roles) or not 1 <= len(traces) <= 64:
        raise ValueError("expected 2..6 roles and 1..64 finite global traces")
    local = {r: [] for r in roles}
    for trace in traces:
        if len(trace) > 32:
            raise ValueError("global trace exceeds 32 interactions")
        paths = {r: [] for r in roles}
        for msg in trace:
            sender, receiver = msg["from"], msg["to"]
            if sender not in paths or receiver not in paths or sender == receiver:
                raise ValueError("invalid communication roles")
            tag, version = _name(msg["tag"]), msg.get("version", 1)
            if type(version) is not int or version < 1:
                raise ValueError("invalid protocol version")
            for role, direction, peer in [(sender, "send", receiver), (receiver, "recv", sender)]:
                effect, token = msg.get("on_" + direction, ("none", ""))
                if effect not in {"none", "open", "close"} or (effect != "none" and not _name(token)):
                    raise ValueError("invalid linear effect")
                paths[role].append((direction, peer, tag, version, effect, token))
        for role in roles:
            local[role].append(paths[role])
    return local


def check_endpoints(endpoints, *, max_states=50000, check_trace_ids=True):
    """Check every finite interleaving. A budget exhaustion is an inconclusive result."""
    roles = tuple(sorted(endpoints))
    if not 2 <= len(roles) <= 6 or not 1 <= max_states <= 200000:
        raise ValueError("invalid protocol dimensions")
    machines = []
    for role in roles:
        edges, ends = [{}], [set()]
        if not 1 <= len(endpoints[role]) <= 64:
            raise ValueError("invalid local language")
        for tid, path in enumerate(endpoints[role]):
            if len(path) > 64:
                raise ValueError("local path too long")
            state = 0
            for event in path:
                op, peer, tag, ver, effect, token = event
                if (
                    op not in {"send", "recv"}
                    or peer not in roles
                    or peer == role
                    or type(ver) is not int
                    or ver < 1
                    or effect not in {"open", "close", "none"}
                ):
                    raise ValueError("invalid local transition")
                _name(tag)
                if effect != "none":
                    _name(token)
                key = (op, roles.index(peer), tag, ver, effect, token)
                if key not in edges[state]:
                    edges[state][key] = len(edges)
                    edges.append({})
                    ends.append(set())
                state = edges[state][key]
            ends[state].add(tid)
        for pos, options in enumerate(edges):
            if ends[pos] and options:
                return dict(ok=False, reason="ambiguous_termination", role=role)
            if len({e[:4] for e in options}) != len(options) or len({e[0] for e in options}) > 1:
                return dict(ok=False, reason="nonprojectable_choice", role=role)
        machines.append((edges, ends))

    nr = len(roles)
    first = ((0,) * nr, ((),) * (nr * nr), frozenset())
    pending, pred = deque([first]), {first: None}
    terminal = 0

    def fail(reason, state, extra=None):
        witness = []
        while pred[state] is not None:
            state, event = pred[state]
            witness.append(event)
        return dict(
            ok=False,
            reason=reason,
            states=len(pred),
            witness=list(reversed(witness)),
            detail=extra,
            complete=reason != "state_budget",
        )

    while pending:
        state = pending.popleft()
        states, queues, held = state
        ids = [machines[i][1][s] for i, s in enumerate(states)]
        if all(ids):
            if any(queues):
                return fail("orphan_message", state)
            if held:
                return fail("lease_leak", state, sorted(held))
            if check_trace_ids and not set.intersection(*ids):
                return fail("unannounced_branch", state)
            terminal += 1
            continue
        progress = False
        for role, pos in enumerate(states):
            for (op, peer, tag, ver, effect, token), nxt in machines[role][0][pos].items():
                ch = role * nr + peer if op == "send" else peer * nr + role
                queue = queues[ch]
                if op == "recv" and (not queue or queue[0] != (tag, ver)):
                    continue
                lease = (roles[role], token)
                if effect == "open" and lease in held or effect == "close" and lease not in held:
                    return fail("linear_use", state, lease)
                new_held = (
                    held | {lease} if effect == "open" else held - {lease} if effect == "close" else held
                )
                updated = list(queues)
                updated[ch] = queue + ((tag, ver),) if op == "send" else queue[1:]
                s = list(states)
                s[role] = nxt
                child = (tuple(s), tuple(updated), new_held)
                progress = True
                if child not in pred:
                    if len(pred) >= max_states:
                        return fail("state_budget", state)
                    pred[child] = (state, [roles[role], op, roles[peer], tag, ver])
                    pending.append(child)
        if not progress:
            return fail("message_mismatch" if any(queues) else "deadlock", state)
    return dict(ok=True, complete=True, states=len(pred), terminal_states=terminal)


def compile_protocol(roles, traces, *, max_states=50000):
    endpoints = project(roles, traces)
    return dict(**check_endpoints(endpoints, max_states=max_states), endpoints=endpoints)

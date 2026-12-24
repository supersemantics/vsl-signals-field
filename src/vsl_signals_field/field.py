"""A Field wraps agents. It adds to each agent's own rules and never loosens them.

Every agent in it is an ordinary Signals Node with its own rules file. The
Field gives them one memory, one ledger and one post, and puts its own rules,
limits, holds and people around all of them.
"""
from __future__ import annotations

import time
import tomllib
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from vsl_signals_node import Action, FolderPost, Node, Outcome, RuleProblem, Run, load_rules
from vsl_signals_node.ledger import FileLedger

OWN_KEYS = {"agents", "outside"}


@dataclass(frozen=True)
class Agent:
    """One agent in the Field: what you would give a Node."""

    name: str
    rules: str | Path | Mapping[str, Any]
    actions: Iterable[Action]
    model: Callable | None = None
    most_steps: int = 20


class Field:
    """Agents that work under the same rules.

    who_is turns proof of identity into a person's name, as in a Node. The
    people in the Field's file may decide anything in it. The people in an
    agent's own file may decide only what that agent's own rules ask.

    inside is for whatever wraps the Field, such as a Signals Cluster. state is
    a folder, or a memory object as in a Node. With a memory object, ledger and
    post must be given too.
    """

    def __init__(self, name: str, *, rules: str | Path | Mapping[str, Any], agents: Iterable[Agent], state: Any,
                 who_is: Callable[[Any], str | None], ledger: Any = None, post: Any = None, inside: Iterable[Any] = (),
                 clock: Callable[[], float] = time.time, durable: bool = True):
        agents = [Agent(a.name, a.rules, tuple(a.actions), a.model, a.most_steps) for a in agents]
        self.name = name
        data = _read(rules)
        problems = _joined_up(data, agents)
        books, every = {}, {}
        for a in agents:
            try:
                books[a.name] = load_rules(a.rules, a.actions)
            except RuleProblem as error:
                problems += [f"{a.name}: {p}" for p in error.problems]
            for action in a.actions:
                same = every.setdefault(action.name, action)
                if _shape(same) != _shape(action):
                    problems.append(f"Two agents have an action called {action.name} with different details")
        problems += _agree(data, books, agents)
        self.rules = None
        try:
            self.rules = load_rules({k: v for k, v in data.items() if k not in OWN_KEYS}, every.values(),
                                    level=f"field:{name}", members=tuple(a.name for a in agents))
        except RuleProblem as error:
            problems += [f"The Field: {p}" for p in error.problems]
        if problems:
            raise RuleProblem(dict.fromkeys(problems))
        if callable(getattr(state, "change", None)):
            if ledger is None or post is None:
                raise ValueError("A Field with a shared memory needs ledger= and post= too")
        else:
            state = Path(state)
            state.mkdir(parents=True, exist_ok=True)
            ledger = FileLedger(state / "evidence.jsonl", fsync=durable) if ledger is None else ledger
            post = post or FolderPost(state / "post")
        books = [self.rules, *inside]
        self.agents = {a.name: Node(a.name, rules=a.rules, actions=a.actions, state=state, who_is=who_is, model=a.model,
                                    ledger=ledger, post=post, inside=books,
                                    most_steps=a.most_steps, clock=clock, durable=durable) for a in agents}
        self._any = next(iter(self.agents.values()))

    def __getitem__(self, name: str) -> Node:
        return self.agents[name]

    @property
    def ledger(self):
        """The one VSL-Core ledger for the whole Field."""
        return self._any.ledger

    # -- work -----------------------------------------------------------

    def run(self, goal: str, *, caller: Mapping[str, Any], case: str | None = None, start: str | None = None) -> str:
        """Start a case with one agent (the first, unless you name one), and take it as far as it can go."""
        run = self.agents[start or self._any.name].run(goal, caller=caller, run_id=case)
        self.carry_on()
        return run.id

    def carry_on(self) -> list[Run]:
        """Let every agent do what it can, until nothing moves. Call it after a person decides, and now and then."""
        moved = []
        quiet = 0
        while quiet < 2:                            # an answer to a letter takes one more round
            now = [r for node in self.agents.values() for r in node.carry_on()]
            moved += now
            quiet = 0 if now else quiet + 1
        return moved

    def resume(self) -> list[Outcome]:
        """After a crash: finish what was under way in every agent. Call it once, before new work."""
        return [o for node in self.agents.values() for o in node.resume()]

    def jobs(self, case: str | None = None) -> dict[str, list[Run]]:
        """How each agent's jobs stand."""
        return {name: [r for r in node.jobs() if case is None or r.id == case or r.id == f"{case}@{name}"]
                for name, node in self.agents.items()}

    def case(self, case: str) -> dict[str, Any]:
        """Who has a case now, how it stands, and everything done in it so far, by any agent."""
        runs = {name: found[0] for name, found in self.jobs(case).items() if found}
        if not runs:
            raise ValueError("There is no such case")
        active = [n for n, r in runs.items() if r.status != "handed over"]
        rows = self._any._memory.rows("SELECT id FROM calls WHERE in_case=? AND status NOT IN ('invalid','moved') ORDER BY rowid", case)
        done = []
        for row in rows:
            t = self._any.trace(row["id"])
            done.append({"agent": t["agents"][-1] if t["agents"][-1] in self.agents else None, "call_id": row["id"],
                         "action": t["action"], "status": t["status"], "reason": t["reason"]})
        return {"with": active[0] if active else None, "status": runs[active[0]].status if active else "handed over",
                "answer": runs[active[0]].answer if active else None, "done": done}

    # -- people ---------------------------------------------------------

    def waiting(self) -> list[dict[str, Any]]:
        """Everything in the Field that needs a person."""
        return [{"agent": name, **w} for name, node in self.agents.items() for w in node.waiting()]

    def approve(self, call_id: str, proof: Any) -> Outcome:
        return self._with(call_id).approve(call_id, proof)

    def decline(self, call_id: str, proof: Any) -> Outcome:
        return self._with(call_id).decline(call_id, proof)

    def settle(self, call_id: str, proof: Any, *, happened: bool) -> Outcome:
        return self._with(call_id).settle(call_id, proof, happened=happened)

    def _with(self, call_id: str) -> Node:
        found = [w["agent"] for w in self.waiting() if w["call_id"] == call_id]
        if not found:
            raise ValueError("That request does not need a person")
        return self.agents[found[0]]

    def holds(self) -> list[dict[str, Any]]:
        return self._any.holds()

    def hold(self, why: str, *, by: str) -> None:
        """Stop every agent in the Field, until one of the Field's people releases it."""
        self._any.hold(why, by=by, key=self.rules.level)

    def release(self, key: str, proof: Any, *, why: str) -> None:
        placed_by = next((h["agent"] for h in self.holds() if h["key"] == key), None)
        self.agents.get(placed_by, self._any).release(key, proof, why=why)


def _read(rules: str | Path | Mapping[str, Any]) -> dict[str, Any]:
    if isinstance(rules, Mapping):
        return dict(rules)
    try:
        return tomllib.loads(Path(rules).read_text(encoding="utf-8"), parse_float=Decimal)
    except tomllib.TOMLDecodeError as error:
        raise RuleProblem([f"The Field's file could not be read: {error}"]) from error


def _shape(action: Action) -> tuple:
    return dict(action.args), sorted(action.fact_names), sorted(action.happened_names), action.risky


def _list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _joined_up(data: dict[str, Any], agents: list[Agent]) -> list[str]:
    """Is the Field's list of agents the same as the agents it was given?"""
    names, listed, out = [a.name for a in agents], data.get("agents"), []
    if not agents:
        out.append("A Field needs at least one agent")
    out += [f"Two agents are called {n}" for n in sorted({n for n in names if names.count(n) > 1})]
    if not isinstance(listed, Mapping) or not all(isinstance(v, Mapping) for v in listed.values()):
        return out + ["List every agent in the Field's file, like [agents.desk]"]
    if not _list(data.get("outside", [])):
        return out + ['outside must be a list of names, like ["warehouse"]']
    out += [f"The Field's file lists {n}, but there is no such agent" for n in listed if n not in names]
    out += [f"{n} is not listed in the Field's file" for n in names if n not in listed]
    known = {*names, *data.get("outside", [])}
    for n, entry in listed.items():
        out += [f"[agents.{n}] {k!r} is not something we know. Is it misspelt?" for k in entry if k != "hands_to"]
        if not _list(entry.get("hands_to", [])):
            out.append(f'[agents.{n}] hands_to must be a list of names')
            continue
        out += [f"{n} hands cases to {to}, which is not in this Field. If that is right, list it under outside"
                for to in entry.get("hands_to", []) if to not in known]
    return out


def _agree(data: dict[str, Any], books: dict[str, Any], agents: list[Agent]) -> list[str]:
    """Both ends of every handover, and the Field, must say the same."""
    out, listed = [], data.get("agents")
    if not isinstance(listed, Mapping) or not all(isinstance(v, Mapping) and _list(v.get("hands_to", [])) for v in listed.values()):
        return out
    outside = data.get("outside", []) if _list(data.get("outside", [])) else []
    allowed = {n: set(v.get("hands_to", [])) for n, v in listed.items()}
    for a in agents:
        can = {x.hands_over_to for x in a.actions if x.hands_over_to}
        out += [f"{a.name} can hand cases to {to}, but the Field does not allow it" for to in sorted(can - allowed.get(a.name, set()))]
        out += [f"The Field lets {a.name} hand cases to {to}, but {a.name} has no action for it" for to in sorted(allowed.get(a.name, set()) - can)]
        if a.name not in books:
            continue
        takes = set(books[a.name].accept_from)
        gives = {n for n, to in allowed.items() if a.name in to}
        out += [f"{n} hands cases to {a.name}, but {a.name} does not accept them from {n}" for n in sorted(gives - takes)]
        out += [f"{a.name} accepts cases from {n}, but the Field does not allow it" for n in sorted(takes - gives - set(outside))]
    return out

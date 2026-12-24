"""A Field only adds. Nothing an agent has can loosen it, and nothing in it loosens an agent."""
import subprocess
import sys
import threading
from contextlib import contextmanager
from itertools import product
from pathlib import Path

import pytest
from vsl_signals_field import Agent, Field
from vsl_signals_node import Action, Ask, CannotStart, FolderPost, Node, RuleProblem, Say, hand_over_to
from vsl_signals_node.memory import Memory

ANA, BEN = {"id": "ana"}, {"id": "ben"}
PEOPLE = {"a": "Own lead", "b": "Other lead", "f": "Field lead", "x": "Stranger"}


class Bank:
    def __init__(self, times=1):
        self.paid, self.times = {}, times

    def pay(self, call):
        self.paid.setdefault(call.id, float(call.args["amount"]) * self.times)

    def look(self, call):
        return {"amount": self.paid[call.id]} if call.id in self.paid else None


def own(person="Own lead", **more):
    return {"business": "T", "rule": [
        {"id": "size", "action": "pay", "say": "own size", "require": "request.amount <= 100"},
        {"id": "ask", "action": "pay", "say": "own ask", "require": "request.amount != 50", "otherwise": "ask a person"},
        {"id": "right", "action": "pay", "say": "own right", "require": "happened.amount == request.amount"}],
        "hold": {"after_refusals": 3, "applies_to": "caller.id"}, "people": {"approve": [person], "release": [person]}, **more}


def shared(*rules, agents=None, **more):
    return {"business": "T", "rule": list(rules), "agents": agents or {"one": {}, "two": {}},
            "people": {"approve": ["Field lead"], "release": ["Field lead"]}, **more}


def pay(bank):
    return Action("pay", run=bank.pay, args={"amount": "number"}, happened=bank.look, happened_names=("amount",),
                  safe_to_retry=True, facts=lambda a, c: {"kind": c.get("kind")} if c.get("kind") else {}, fact_names=("kind",))


def field(folder, *rules, bank=None, two=None, ones=None, **more):
    bank = bank or Bank()
    return Field("team", rules=shared(*rules, **more), state=folder, who_is=PEOPLE.get, durable=False, agents=[
        Agent("one", ones or own(), [pay(bank)]), Agent("two", two or own("Other lead"), [pay(bank)])])


def ask(node, amount, caller=ANA, **more):
    return node.ask("pay", {"amount": amount}, caller=caller, **more)


LIMIT = {"id": "total", "action": "pay", "say": "team total", "add_up": "request.amount", "never_more_than": 120,
         "otherwise": "ask a person"}


# -- every mix of an agent's rule and the Field's -----------------------

@pytest.mark.parametrize("mine, theirs", list(product(["yes", "no", "ask"], repeat=2)))
def test_the_stricter_answer_wins_and_the_right_person_decides(tmp_path, mine, theirs):
    def rule(name, says):
        return {"id": name, "action": "pay", "say": name, "require": f"request.amount {'>' if says == 'yes' else '<'} 0",
                "otherwise": "ask a person" if says == "ask" else "refuse"}
    right = own()["rule"][2]
    expected = "refused" if "no" in (mine, theirs) else "waiting" if "ask" in (mine, theirs) else "done"
    for proof in "abfx":
        made = own()
        made["rule"] = [rule("same name", mine), right]
        f = field(tmp_path / proof, rule("same name", theirs), ones=made)
        out = ask(f["one"], 10)
        assert out.status == expected
        if expected != "waiting":
            continue
        allowed = proof == "f" or (proof == "a" and theirs == "yes")
        if allowed:
            assert f.approve(out.call_id, proof).status == "done"
        else:
            with pytest.raises(PermissionError):
                f.approve(out.call_id, proof)
            assert [w["status"] for w in f.waiting()] == ["waiting"]


def test_a_person_says_no_at_either_level(tmp_path):
    f = field(tmp_path, {"id": "r", "action": "pay", "say": "r", "require": "request.amount > 99", "otherwise": "ask a person"})
    assert f.decline(ask(f["one"], 5).call_id, "a").status == "declined"      # saying no loosens nothing


def test_the_field_decides_what_a_missing_fact_means_for_its_rules(tmp_path):
    f = field(tmp_path, {"id": "k", "action": "pay", "say": "k", "require": 'fact.kind == "ok"'}, if_a_fact_is_missing="refuse")
    assert ask(f["one"], 5).status == "refused" and ask(f["one"], 5, {"id": "ana", "kind": "ok"}).status == "done"


# -- limits -------------------------------------------------------------

def test_one_total_for_every_agent_and_customer(tmp_path):
    f = field(tmp_path, LIMIT)
    assert [ask(f["one"], 60).status, ask(f["two"], 55, BEN).status, ask(f["two"], 6, BEN).status, ask(f["one"], 5).status] == [
        "done", "done", "waiting", "done"]


def test_two_agents_cannot_both_take_the_last_of_it(tmp_path):
    bank = Bank()
    f = field(tmp_path, {**LIMIT, "never_more_than": 40, "otherwise": "refuse"}, bank=bank)
    start = threading.Barrier(8)

    def go(i):
        start.wait()
        ask(f["one" if i % 2 else "two"], 10, {"id": str(i)})
    threads = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [t.start() for t in threads], [t.join() for t in threads]
    assert sum(bank.paid.values()) == 40


# -- holds --------------------------------------------------------------

def test_refusals_add_up_across_agents(tmp_path):
    patient = {"hold": {"after_refusals": 9, "applies_to": "caller.id"}}
    f = field(tmp_path, hold={"after_refusals": 3, "applies_to": "caller.id"}, ones=own(**patient), two=own("Other lead", **patient))
    for name in ("one", "two", "one"):
        assert ask(f[name], 500).status == "refused"
    assert [ask(f["two"], 5).status, ask(f["one"], 5, BEN).status] == ["held", "done"]
    key, = [h["key"] for h in f.holds()]
    for proof in "abx":
        with pytest.raises(PermissionError):
            f.release(key, proof, why="please")
    f.release(key, "f", why="checked")
    assert ask(f["two"], 5).status == "done"


def test_an_agents_people_release_only_their_own_holds(tmp_path):
    f = field(tmp_path)
    for _ in range(3):
        ask(f["one"], 500)
    key, = [h["key"] for h in f.holds()]
    for release in (lambda: f.release(key, "b", why="x"), lambda: f["two"].release(key, "b", why="x")):
        with pytest.raises(PermissionError):
            release()
    f.release(key, "a", why="ok")
    f["one"].hold("x", by="a tool")
    f["two"].release("agent:one", "f", why="the Field's people can release anything in it")
    assert f.holds() == []


def test_stopping_the_whole_field(tmp_path):
    f = field(tmp_path)
    f.hold("something is odd", by="a tool")
    out = [ask(f[n], 5, who) for n in ("one", "two") for who in (ANA, BEN)]
    assert {o.status for o in out} == {"held"} and "Field lead" in out[0].reason and "Own lead" not in out[0].reason
    assert ask(field(tmp_path)["one"], 5).status == "held"      # after a restart too
    f.release("field:team", "f", why="fine")
    assert ask(f["one"], 5).status == "done"


@pytest.mark.parametrize("wide", [True, False])
def test_a_wrong_result_can_stop_everyone(tmp_path, wide):
    bank = Bank(times=10)
    f = field(tmp_path, bank=bank, hold={"after_refusals": 9, "applies_to": "caller.id", **({"wrong_result_holds": "field"} if wide else {})})
    out = ask(f["one"], 5)
    bank.times = 1
    assert out.status == "drift" and ask(f["two"], 5, BEN).status == ("held" if wide else "done")
    for h in f.holds():
        with pytest.raises(ValueError, match="right first"):
            f.release(h["key"], "f", why="x")
    f.settle(out.call_id, "a", happened=True)                   # it broke only the agent's own rule
    for h in f.holds():
        f.release(h["key"], "f", why="put right")
    assert ask(f["two"], 5, BEN).status == "done"


def test_a_result_that_breaks_the_fields_rule_needs_the_fields_people(tmp_path):
    bank = Bank(times=10)
    f = field(tmp_path, {"id": "top", "action": "pay", "say": "never this much", "require": "happened.amount <= 40"}, bank=bank,
              ones={**own(), "rule": [*own()["rule"][:2], {"id": "right", "action": "pay", "say": "x", "require": "happened.amount > 0"}]})
    assert ask(f["one"], 4).status == "done"
    out = ask(f["one"], 5)
    assert out.status == "drift"
    with pytest.raises(PermissionError):
        f.settle(out.call_id, "a", happened=True)
    assert f.settle(out.call_id, "f", happened=True).status == "done"


# -- getting round it ---------------------------------------------------

def test_an_agent_cannot_be_started_without_its_field(tmp_path):
    f = field(tmp_path, LIMIT)
    ask(f["one"], 5)
    for name in ("one", "new"):
        with pytest.raises(CannotStart, match="belongs to field:team"):
            Node(name, rules=own(), actions=[pay(Bank())], state=tmp_path, who_is=PEOPLE.get, durable=False)
    with pytest.raises(CannotStart, match="belongs to field:team"):
        Field("other", rules=shared(agents={"one": {}}), state=tmp_path, who_is=PEOPLE.get, durable=False,
              agents=[Agent("one", own(), [pay(Bank())])])


def test_agents_can_join_a_field_and_bring_what_they_used(tmp_path):
    alone = Node("one", rules=own(), actions=[pay(Bank())], state=tmp_path, who_is=PEOPLE.get, durable=False)
    ask(alone, 100)
    assert ask(field(tmp_path, LIMIT)["two"], 30, BEN).status == "waiting"


# -- cases --------------------------------------------------------------

def steps(*todo):
    def model(messages, tools):
        n = sum("action" in m for m in messages if m["from"] == "model")
        return todo[n] if n < len(todo) else Say("done")
    return model


def rule_for(action):
    return {"id": action, "action": action, "say": "not for ever", "add_up": "times", "never_more_than": 50}


def moving(folder, one, two, bank=None, post=None, outside=(), must_do=("pay",), **more):
    bank = bank or Bank()
    targets = ["two", *outside]
    first = own()
    first["rule"] += [rule_for(f"hand_over_to_{t}") for t in targets]
    second = own("Other lead", handover={"accept_from": ["one"]})
    return Field("team", state=folder, who_is=PEOPLE.get, durable=False, post=post,
                 rules=shared(agents={"one": {"hands_to": targets}, "two": {}}, outside=list(outside), job={"must_do": list(must_do)}, **more),
                 agents=[Agent("one", first, [pay(bank), *(hand_over_to(t) for t in targets)], one, 5),
                         Agent("two", second, [pay(bank)], two, 5)])


def give(to="two"):
    return Ask(f"hand_over_to_{to}", {"note": "yours"})


PAY = Ask("pay", {"amount": 5})


def test_a_case_cannot_close_until_the_field_is_satisfied(tmp_path):
    f = moving(tmp_path, steps(give()), steps(PAY))
    f.run("x", caller=ANA, case="j")
    now = f.case("j")
    assert (now["with"], now["status"]) == ("two", "finished")
    assert [(d["agent"], d["action"]) for d in now["done"]] == [("one", "hand_over_to_two"), ("two", "pay")]
    lazy = moving(tmp_path / "2", steps(), steps())
    lazy.run("x", caller=ANA, case="j")
    assert lazy.case("j")["status"] == "out of steps"


def test_work_done_by_one_agent_counts_for_the_case(tmp_path):
    f = moving(tmp_path, steps(PAY, give()), steps())
    f.run("x", caller=ANA, case="j")
    assert (f.case("j")["with"], f.case("j")["status"]) == ("two", "finished")


def test_a_case_leaves_the_field_only_when_the_field_is_satisfied(tmp_path):
    post = FolderPost(tmp_path / "post")
    book = own("Other lead", handover={"accept_from": ["one"]})
    away = Node("away", rules=book, actions=[pay(Bank())], state=tmp_path / "away", who_is=PEOPLE.get, durable=False,
                post=post, model=steps(PAY))
    f = moving(tmp_path / "f", steps(give("away"), PAY, give("away")), steps(), post=post, outside=["away"])
    f.run("x", caller=ANA, case="j")
    said = [m["status"] for m in f["one"].jobs()[0].messages if m["from"] == "result"]
    assert said == ["refused", "done", "unsure"]
    away.carry_on()
    f.carry_on()
    assert f.case("j")["status"] == "handed over" and away.jobs()[0].status == "finished"


def test_one_ledger_tells_the_whole_story(tmp_path):
    f = moving(tmp_path, steps(give()), steps(PAY))
    f.run("x", caller=ANA, case="j")
    entries = list(f.ledger.store.all_entries())
    assert f.ledger.verify_integrity() and f.ledger.audit().all_passed
    assert {tuple(e.payload["started"]["inside"]) for e in entries if "started" in e.payload} == {("field:team",)}
    origins = [e.payload["origin"] for e in entries if "origin" in e.payload]
    assert len({o["asked_by"] for o in origins}) == 1 and max(len(o["through"]) for o in origins) == 2
    f2 = field(tmp_path / "2", LIMIT)
    ask(f2["one"], 5)
    assert any(e.payload.get("primitive_name") == "field:team/total" for e in f2.ledger.store.all_entries())


class Stop(BaseException):
    pass


@pytest.mark.parametrize("part", range(4))
def test_stopped_at_every_point(tmp_path, monkeypatch, part):
    count, stop_at = 0, None

    def tick():
        nonlocal count, stop_at
        count += 1
        if count == stop_at:
            stop_at = None
            raise Stop
    real = Memory.change

    @contextmanager
    def change(self):
        tick()
        with real(self) as db:
            yield db
        tick()
    monkeypatch.setattr(Memory, "change", change)

    def tell(folder, at):
        nonlocal count, stop_at
        bank = Bank()
        f = moving(folder, steps(give()), steps(PAY), bank)
        count, stop_at = 0, at
        try:
            f.run("x", caller=ANA, case="j")
        except Stop:
            f = moving(folder, steps(give()), steps(PAY), bank)
            f.resume()
            f.run("x", caller=ANA, case="j") if not f["one"].jobs() else f.carry_on()
        points = count
        assert (f.case("j")["with"], f.case("j")["status"], list(bank.paid.values())) == ("two", "finished", [5.0]), at
        assert f.ledger.verify_integrity() and f.ledger.audit().all_passed
        return points
    points = tell(tmp_path / "whole", None)
    assert points > 20
    for at in range(1 + part, points + 1, 4):
        tell(tmp_path / str(at), at)


# -- mistakes in the files ----------------------------------------------

@pytest.mark.parametrize("change, says", [
    ({"agents": {"one": {}}}, "two is not listed in the Field's file"),
    ({"agents": {"one": {}, "two": {}, "three": {}}}, "lists three, but there is no such agent"),
    ({"agents": {"one": {"hands_to": ["two"]}, "two": {}}}, "one has no action for it"),
    ({"agents": {"one": {"hands_to": ["bank"]}, "two": {}}}, "bank, which is not in this Field"),
    ({"agents": {"one": {"hands": []}, "two": {}}}, "Is it misspelt"),
    ({"agents": []}, "List every agent"),
    ({"outside": "bank"}, "outside must be a list"),
    ({"people": {}}, "could never be lifted"),
    ({"job": {"must_do": ["fly"]}}, "no action called 'fly'"),
    ({"hold": {"after_refusals": 3, "applies_to": "agent"}}, 'must be "field"'),
    ({"handover": {"accept_from": ["x"]}}, "Is it misspelt"),
    ({"rule": [{"id": "r", "action": "fly", "say": "x", "require": "request.x == 1"}]}, "The Field:")])
def test_mistakes_are_found_before_anything_starts(tmp_path, change, says):
    with pytest.raises(RuleProblem) as problem:
        Field("team", rules={**shared(), **change}, state=tmp_path / "s", who_is=PEOPLE.get,
              agents=[Agent(n, own(), [pay(Bank())]) for n in ("one", "two")])
    assert says in str(problem.value) and not (tmp_path / "s").exists()


def test_both_ends_of_a_handover_must_agree(tmp_path):
    book = own()
    book["rule"].append(rule_for("hand_over_to_two"))

    def make(agents, two):
        Field("team", rules=shared(agents=agents), state=tmp_path, who_is=PEOPLE.get,
              agents=[Agent("one", book, [pay(Bank()), hand_over_to("two")]), Agent("two", two, [pay(Bank())])])
    takes = own(handover={"accept_from": ["one"]})
    with pytest.raises(RuleProblem, match="one can hand cases to two, but the Field does not allow it"):
        make({"one": {}, "two": {}}, takes)
    with pytest.raises(RuleProblem, match="two does not accept them from one"):
        make({"one": {"hands_to": ["two"]}, "two": {}}, own())
    with pytest.raises(RuleProblem, match="two accepts cases from stranger"):
        make({"one": {"hands_to": ["two"]}, "two": {}}, own(handover={"accept_from": ["one", "stranger"]}))


def test_the_example(tmp_path):
    file = Path(__file__).parents[1] / "examples" / "refund_team" / "refund_team.py"
    done = subprocess.run([sys.executable, str(file)], capture_output=True, text=True, timeout=90)
    alone, together = done.stdout.split("The same three as a Field")
    assert "Paid in all: $1200" in alone and "customer told: nothing" in alone.splitlines()[-3] + alone.splitlines()[-2] + alone.splitlines()[-4], done.stderr
    assert "Paid in all: $900" in together and "customer told: We can't refund this order." in together
    assert "The Head of support approves it. Paid in all: $1200, and dan is told" in together


def test_the_model_is_told_what_the_fields_people_can_allow(tmp_path):
    seen = []

    def model(messages, tools):
        seen.extend(tools)
        return Say("ok")
    f = Field("team", rules=shared(LIMIT, agents={"one": {}}), state=tmp_path, who_is=PEOPLE.get, durable=False,
              agents=[Agent("one", own(), [pay(Bank())], model)])
    f.run("x", caller=ANA)
    assert seen[0]["a_person_can_allow"] == ["own ask", "team total"]


@pytest.mark.skipif(not (Path(__file__).parents[2] / "vsl-signals-node" / "examples").exists(), reason="needs the Node folder beside this one")
def test_the_real_model_comparison_counts_correctly():
    sys.path.insert(0, str(Path(__file__).parents[1] / "examples" / "live_model"))
    import compare_field
    shop = compare_field.shop
    models = {"desk": shop.desk_model, "payments": shop.payments_model, "messages": shop.messages_model}
    alone, together = (compare_field.one_day(build, models) for build in (shop.on_their_own, shop.as_a_field))
    assert (alone["paid"], together["paid"], together["waiting_for_a_person"]) == (1200, 900, [("dan", 300)])
    assert not alone["cases"][3]["told"] and together["cases"][3]["told"]

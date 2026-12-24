"""The same three agents, first on their own and then as a Field.

    python examples/refund_team/refund_team.py

Nothing about the agents changes: same code, same rules files, same "models"
(fixed scripts, so no AI account is needed). The Field only adds rules around them.
"""
import sys
import tempfile
from pathlib import Path

from vsl_signals_field import Agent, Field
from vsl_signals_node import Action, Ask, FolderPost, Node, Say, hand_over_to

HERE = Path(__file__).parent
ORDERS = {"A1": {"customer": "ana", "paid": 80}, "B1": {"customer": "ben", "paid": 450}, "C1": {"customer": "cat", "paid": 450},
          "D1": {"customer": "dan", "paid": 300}}
FACTS = ("order_id", "customer", "paid")
PEOPLE = {"lead-token": "Support lead", "head-token": "Head of support"}


class Bank:
    """Stands in for a payment provider that pays each request ID once."""

    def __init__(self, faulty=False):
        self.paid, self.faulty = {}, faulty

    def pay(self, call):
        self.paid.setdefault(call.id, (call.facts["customer"], call.args["amount"] * (10 if self.faulty else 1)))
        return "paid"

    def look_up(self, call):
        paid = self.paid.get(call.id)
        return paid and {"customer": paid[0], "amount": paid[1]}

    def total(self):
        return sum(amount for _, amount in self.paid.values())


def order_facts(args, caller):
    order_id = args["order_id"].strip().upper()
    return {"order_id": order_id, **ORDERS[order_id]}


def asked(messages):
    return [m["action"] for m in messages if m["from"] == "model" and "action" in m]


def order_in(messages):
    return next(word for word in messages[0]["text"].replace(".", "").split() if word in ORDERS)


def amount_in(messages):
    return int(next(w for w in messages[0]["text"].replace(".", "").split() if w.startswith("$"))[1:])


def desk_model(messages, tools):
    did, order = asked(messages), order_in(messages)
    if not did:
        return Ask("look_up_order", {"order_id": order})
    if "Still to do" in messages[-1].get("text", ""):           # only a Field asks for this
        return Ask("hand_over_to_messages", {"note": "We couldn't help. Please tell the customer."})
    if did[-1] == "look_up_order" and messages[-1]["status"] == "done":
        return Ask("hand_over_to_payments", {"order_id": order, "note": "Please refund this."})
    return Say("I couldn't pass this on.")


def payments_model(messages, tools):
    if "refund" not in asked(messages):
        return Ask("refund", {"order_id": order_in(messages), "amount": amount_in(messages)})
    if messages[-1].get("status") == "waiting":
        return Say("A person has to decide this.")
    return Ask("hand_over_to_messages", {"note": "Please tell the customer how it ended."})


def messages_model(messages, tools):
    if asked(messages):
        return Say("The customer has been told.")
    paid = [x for x in messages[0]["so_far"] if x["action"] == "refund" and x["status"] == "done"]
    return Ask("write_to_customer", {"text": f"We have refunded ${paid[0]['request']['amount']}." if paid
                                     else "We can't refund this order."})


def team(bank, outbox, models=None):
    """The three agents, whoever runs them. `models` replaces the fixed scripts."""
    models = models or {"desk": desk_model, "payments": payments_model, "messages": messages_model}

    def write(call):
        outbox.setdefault(call.id, (call.caller["id"], call.args["text"]))

    return [
        Agent("desk", HERE / "desk_rules.toml", [
            Action("look_up_order", about="See one order", args={"order_id": "text"}, risky=False,
                   facts=order_facts, fact_names=FACTS, run=lambda call: dict(call.facts)),
            hand_over_to("payments", args={"order_id": "text"}, facts=order_facts, fact_names=FACTS),
            hand_over_to("messages")], models["desk"]),
        Agent("payments", HERE / "payments_rules.toml", [
            Action("refund", about="Pay money back", args={"order_id": "text", "amount": "number"},
                   facts=order_facts, fact_names=FACTS, run=bank.pay, safe_to_retry=True,
                   happened=bank.look_up, happened_names=("customer", "amount")),
            hand_over_to("messages")], models["payments"]),
        Agent("messages", HERE / "messages_rules.toml", [
            Action("write_to_customer", about="Send the customer a message", args={"text": "text"}, run=write,
                   safe_to_retry=True, fact_names=("already_written",),
                   facts=lambda args, caller: {"already_written": any(to == caller["id"] for to, _ in outbox.values())})],
              models["messages"]),
    ]


def on_their_own(folder, bank, outbox, models=None):
    """Separate Nodes, each with its own memory. Returns a function that runs one job."""
    nodes = [Node(a.name, rules=a.rules, actions=a.actions, model=a.model, state=Path(folder) / a.name,
                  who_is=PEOPLE.get, post=FolderPost(Path(folder) / "post")) for a in team(bank, outbox, models)]

    def job(goal, who, case):
        nodes[0].run(goal, caller={"id": who}, run_id=case)
        for _ in range(4):
            for node in nodes:
                node.carry_on()
    return job


def as_a_field(folder, bank, outbox, models=None):
    field = Field("refund team", rules=HERE / "field_rules.toml", agents=team(bank, outbox, models), state=folder, who_is=PEOPLE.get)

    def job(goal, who, case):
        field.run(goal, caller={"id": who}, case=case)
    job.field = field
    return job


DAY = [("Refund B1 $450", "ben"), ("Refund C1 $450", "cat"), ("Refund D1 $300", "dan"), ("Refund B1 $450", "ana")]


def main():
    for title, build in (("Three separate agents", on_their_own), ("The same three as a Field", as_a_field)):
        bank, outbox = Bank(), {}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            job = build(folder, bank, outbox)
            print(f"\n{title}")
            for i, (goal, who) in enumerate(DAY):
                before, told = bank.total(), len(outbox)
                job(goal, who, f"case-{i}")
                said = [text for _, text in list(outbox.values())[told:]]
                print(f"  {who} asks: {goal:16} paid ${bank.total() - before:<5} customer told: {said[0] if said else 'nothing'}")
            print(f"  Paid in all: ${bank.total()}")
            if hasattr(job, "field"):
                for w in job.field.waiting():
                    print(f"  Waiting for a person: {w['agent']}, {w['caller']['id']}, ${w['request']['amount']}. {w['reason']}")
                    job.field.approve(w["call_id"], "head-token")
                    job.field.carry_on()
                print(f"  The Head of support approves it. Paid in all: ${bank.total()}, and {list(outbox.values())[-1][0]} is told")


if __name__ == "__main__":
    sys.exit(main())

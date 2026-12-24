# Signals Field

> **This repo has moved.** Node, Field and Cluster are now one package: **[vsl-signals](https://github.com/supersemantics/vsl-signals)**. This one gets no more updates. The [changelog](https://github.com/supersemantics/vsl-signals/blob/main/CHANGELOG.md) shows how to switch.

One set of shared rules around several agents.

Each agent is a [Signals Node](https://github.com/supersemantics/vsl-signals-node) with its own rules file. A Field wraps them: one memory, one ledger, and its own rules, limits, holds and people on top. **A Field only adds. Nothing in an agent's own file can loosen it.**

Version 0.2.1 is an early release for trying out, not for production. It needs Python 3.11 or newer.

## Why

Three agents can each follow their own rules and still get it wrong together. Run the same three agents both ways:

```
pip install git+https://github.com/supersemantics/vsl-signals-node
git clone https://github.com/supersemantics/vsl-signals-field
cd vsl-signals-field
pip install -e .
python examples/refund_team/refund_team.py
```

| | On their own | As a Field |
|---|---|---|
| The team may refund $1,000 a day | Nobody knows the total: $1,200 is paid | $900 is paid, and $300 waits for the Head of support |
| Someone asks for another customer's order | Refused, and the customer hears nothing | Refused, and the case can't close until the customer is told |

The agents' code and rules files are the same in both. The "models" are fixed scripts, so no AI account is needed.

We also tried it with a live model, Claude Haiku 5.5, twice each way, with pretend payments. All three agents were told the $1,000 limit. On their own they still paid $1,200. As a Field they paid $900, and the last $300 went to a person. The model told the customer the outcome both ways, so the second row made no difference there. To run it, clone vsl-signals-node beside this folder and see [`compare_field.py`](examples/live_model/compare_field.py).

## The Field's file

```toml
business = "Online shop"

[agents.desk]                           # every agent, and who it may hand cases to
hands_to = ["payments", "messages"]
[agents.payments]
hands_to = ["messages"]
[agents.messages]

[[rule]]
id = "TEAM-01"
action = "refund"
say = "The whole team refunds at most $1,000 a day"
add_up = "request.amount"
for_each = "everyone"
within = "1 day"
never_more_than = 1000
otherwise = "ask a person"

[job]                                   # what every case needs, whichever agent does it
must_do = ["write_to_customer"]

[hold]
after_refusals = 3                      # refusals by any of the agents
within = "1 day"
applies_to = "caller.id"                # or "field"
wrong_result_holds = "field"            # a wrong result stops everyone

[people]
approve = ["Head of support"]
release = ["Head of support"]
```

Rules are written as in a Node. Then:

```python
from vsl_signals_field import Agent, Field

field = Field("refund team", rules="field_rules.toml", state="state", who_is=who_is, agents=[
    Agent("desk", "desk_rules.toml", [...], model),
    Agent("payments", "payments_rules.toml", [...], model),
    Agent("messages", "messages_rules.toml", [...], model)])

field.run("Refund A1 $80", caller={"id": "ana"}, case="case-1")
field.case("case-1")        # who has it, how it stands, what was done
field.waiting()             # everything that needs a person
field.carry_on()            # call it after a person decides, and now and then
field.hold("Something is odd", by="monitoring")     # stop every agent
```

Mistakes in any of the files, including two agents that disagree about a handover, are all listed before anything starts.

## In VSL terms

A Field's rules are **Field Pre-Nodes** and **Field Invariants**: they are checked on top of each agent's own. A hold on the Field is a **Terminal State** for every agent in it, and its `[people]` are the **Governance Authority**. [VOCABULARY.md](VOCABULARY.md) explains every term for Node, Field and Cluster, and says where Signals doesn't fully match VSL yet.

## Who decides what

| | The agent's own people | The Field's people |
|---|---|---|
| Approve what the agent's rules ask | Yes | Yes |
| Approve what the Field's rules ask | No | Yes |
| Release a hold that agent's rules placed | Yes | Yes |
| Release a hold another agent's rules placed | No | Yes |
| Release a hold the Field placed | No | Yes |
| Say no to a request | Yes | Yes |

## Cases that leave the Field

List the other agent under `outside = ["warehouse"]` and give both the same `post`. A case can leave only when everything the Field's `[job]` asks for is done.

That agent has to be a Signals Node. A bridge to agents built on other frameworks is planned.

## What it does not do

- On its own it runs on one machine. For several, use [Signals Cluster](https://github.com/supersemantics/vsl-signals-cluster).
- A shared limit covers one action. It can't add refunds and vouchers together yet.
- An agent started through its Field can't be started without it by mistake. Someone who can edit the `state` folder can still get round that. Lock it, as for a Node.
- Handover letters and ledger entries are not signed yet.

## Tests

```
pip install -e .[dev]
pytest -n 8
```

Apache 2.0 licence. See [LICENSE](LICENSE).

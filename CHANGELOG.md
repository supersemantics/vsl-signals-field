# Changelog

## 0.2.1 (2026-12-23)

- `VOCABULARY.md` gives the VSL name for each part of Signals, layer by layer, and says what does not fully match VSL yet. It is the same page in the Node, Field and Cluster repos. No code changes.

## 0.2.0 (2026-12-23)

- A Field can be wrapped by a Signals Cluster (`inside=`), and share a memory with Fields on other machines.
- Needs Signals Node 0.6.

## 0.1.1

- Each agent's model is told which of the Field's rules a person can allow an exception to. Needs Signals Node 0.4.1.
- Example: the same three agents on a real model, separate and as a Field.

## 0.1.0

First version: shared rules, limits, holds and people around several Signals Node agents, one memory and one ledger, who may hand cases to whom, and what every case needs before it can close.

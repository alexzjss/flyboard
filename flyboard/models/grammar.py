"""Canonical, headerless subset of the Fly EBNF in docs/ARCHITECTURE.md."""
from __future__ import annotations

import json
import re
from collections.abc import Iterable

from flyboard.core.graph import ROLES, STATES


def alternatives(values: Iterable[str]) -> str:
    return " | ".join(json.dumps(value) for value in values)


def fly_grammar(refs: Iterable[str], slots: Iterable[str]) -> str:
    refs = sorted({ref for ref in refs if re.fullmatch(r"[a-zA-Z0-9_.:-]+", ref)})
    slots = sorted(set(slots))
    edits = (' | "type " slot | "set " selector " = " slot' if slots else "")
    ref = "ref | " if refs else ""
    extras = []
    if refs:
        extras.append("ref ::= " + alternatives(f"@{item}" for item in refs))
    if slots:
        extras.append("slot ::= " + alternatives(f'"{{{name}}}"' for name in slots))
    # Python splitlines() treats these Unicode characters as line endings even inside quotes.
    return rf'''root ::= "-- abstain" | step ("\n" step){{0,3}} "\n"?
step ::= (action post? | "wait" post) (" within " [1-9] [0-9]{{0,3}} "ms")?
action ::= ("invoke " | "focus ") selector | "toggle " selector (" on" | " off") | "scroll " selector (" up" | " down") | ("key " | "open ") string{edits}
selector ::= {ref}"focused" | "visual " string | role (" " string)? (" id " string)? (" in " selector)?
role ::= {alternatives(sorted(ROLES | {"any"}))}
post ::= " => " condition (" and " condition)*
condition ::= "changed" | ("exists " | "gone " | "focused ") selector | "value " selector (" == " | " contains ") string | "state " selector (" not")? " " state
state ::= {alternatives(sorted(STATES))}
string ::= "\"" ([^"\\\x00-\x1f\x85\u2028\u2029] | "\\" (["\\/bfnrt] | "u" [0-9a-fA-F]{{4}}))* "\""
''' + "\n".join(extras) + "\n"


POINT_GRAMMAR = r'''root ::= "null" | "{\"x\":" coord ",\"y\":" coord "}"
coord ::= "0" | [1-9] [0-9]{0,2} | "1000"
'''

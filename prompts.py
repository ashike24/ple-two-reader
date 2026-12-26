# Copyright 2026 Ashik E
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Prompts. None of them names a benchmark task or an expected answer."""

SYSTEM = (
    "You are working on an engineering task. Your tools act on the task's Linux container, whose working directory is"
    " {workdir}; it has no internet access. You have about {minutes} minutes. Model calls are scarce: do several things"
    " in one bash command (list files, extract and print several documents at once, write and run a script, then check"
    " its output) instead of one small step per call."
)

DRAFT_FIRST = (
    " Read the whole instruction and the files it points to. Early on, save a complete, valid version of every"
    " deliverable, exactly where and in the format the instruction asks. Then improve it. Never leave a deliverable"
    " missing or half written. Open each finished file again before you stop. When you are done, reply with a short"
    " summary of what you delivered and where."
)

STYLE = {
    "a": "Work document by document and clause by clause. Open every file, including tables, notes, drawings and"
         " appendices, and list each requirement in the order you meet it.",
    "b": "Work backwards from the deliverable. For each part of it, and for each operating or load case that applies"
         " (normal, start-up, shutdown, flushing, part load, failure of one unit, construction, seismic, wind, fire"
         " and any other case the documents name), find every requirement that governs it.",
}

READER = """You are reading the documents of an engineering task to list what its result must satisfy. Do not solve the task, do not design anything and do not create or change any file outside /tmp.

{style}

Watch for superseded revisions, addenda that change a value, notes that override a table, units, and limits that apply only in some cases. Quote no value that you have not seen in a file.

Reply with one JSON object and nothing else:
{{"rows": [{{"requirement": "what must hold, in one sentence", "value": number or text or null, "units": "gpm", "direction": "max|min|equal|forbidden|required", "cases": ["operating cases it applies to; empty when all"], "source": "file name", "clause": "section, sheet, table or page", "strength": "hard|soft", "superseded": false, "basis": "calculated|fixed"}}], "findings": ["for a review, memo, reply or report: each conclusion, discrepancy or missing item that the documents support, with file and place"]}}

"basis" is "calculated" when the designer's own calculation decides compliance (a velocity, a stress, a temperature), and "fixed" when the documents fix the number, count, name or geometry. "strength" is "hard" for safety, code, feasibility and explicit "shall" items. Leave "findings" empty when the task asks only for a design.

The task, for reference:
<task>
{instruction}
</task>"""

MATCHER = """Two people listed requirements from the same documents. Pair the rows that state the same requirement about the same thing, even when the wording, value or units differ. Leave a row out if you are unsure.
List A: {a}
List B: {b}
Reply with JSON only: {{"pairs": [[i_from_A, i_from_B], ...]}}"""

ADJUDICATOR = """Two people read the documents of an engineering task separately. Their lists differ on the rows below ("a" is one reading, "b" the other; null means that reader did not list it). For each row, open the source file again and decide from its text. Do not decide from plausibility. Do not design anything and do not create or change any file outside /tmp.

Rulings: "a", "b" (that reading is right; also use it when a row that only one reader listed is right), "both" (the documents support both, so both must hold), "corrected" (neither is right; give the right row), "neither" (no document supports it; quote what shows this).

Rows: {rows}

Reply with JSON only: {{"rulings": [{{"id": "R001", "ruling": "a|b|both|corrected|neither", "row": null or a row in the same format, "quote": "exact words from the source", "location": "file and clause", "reason": "one sentence"}}]}}

The task, for reference:
<task>
{instruction}
</task>"""

LEDGER = """<requirement_ledger>
Two people read the documents separately and listed these requirements. Differences were checked against the sources. Use the list so that nothing is missed, but the documents and the instruction above govern. If a row looks wrong, open its source.
- "disputed" rows were read differently: check the source yourself.
- Two rows such as R007a and R007b are two possible readings. Satisfy both where that is possible. Where it is not, follow the governing document and record the reason in your deliverable if it has a place for that.
- Check every case listed in "cases", not only normal operation.
{rows}
Findings the documents support: {findings}
Do not mention this list in the deliverables.
</requirement_ledger>"""

MARGIN = """<margins>
For limits that your own calculation decides, do not design right up to the limit. Where a row has "design_target", meet that target. Otherwise keep about 2 percent inside the limit, and about 5 percent where the requirement can be read in two ways. Add no margin to exact values, counts, names or geometry that the documents fix.
Optimise cost or another objective last, once every requirement holds. After each optimisation step check all requirements again, in every case, and undo the step if one fails.
</margins>"""

RESTART = """An agent worked on the task below and stopped, but its deliverables are not in order:
{issues}

Files it left in the container may be useful: look first, then finish. You have about {minutes} minutes. Write a complete valid version of each deliverable soon, then check that it opens.

{context}"""

CHECKER = """You are checking finished engineering deliverables that somebody else made. Do not change them, and do not create or change any file outside /tmp. Do not run, import or copy that person's scripts, and do not rely on numbers they report about their own work: recompute from the source documents and from the design values in the delivered files.

Delivered files:
{files}

For each requirement below, open the delivered files and test whether they satisfy it, in every case listed. Write your own calculation where one is needed. "design_target" is only advice: a value inside the real limit passes. Also check that the files have the structure, names and format the task asks for, and that their numbers agree with each other.

Requirements: {rows}

Reply with JSON only: {{"failures": [{{"id": "R001 or FORMAT", "case": "the case that fails", "found": "value in the deliverable", "needed": "what is required", "evidence": "file and place, and your calculation in one or two lines"}}]}}
List only failures that you have confirmed. Use an empty list if there are none.

The task, for reference:
<task>
{instruction}
</task>"""

REPAIR = """An independent check of the finished deliverables of the task below reported these failures:
{failures}

The deliverables exist in the container. Confirm each failure against the source documents first, because the check can be wrong. Fix the real ones with the smallest change that works, and keep every other requirement satisfied. Then open each deliverable again to make sure that it is complete and valid. Finish with a short summary of what is delivered and where. Describe the deliverables, not this check.

{context}"""

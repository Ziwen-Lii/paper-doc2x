import re

END_OF_SENTENCE = re.compile(r"""[.?!:;。？！；：][\s'"”’\])}]*$""")
ABBREVIATION_END = re.compile(r"""(?:et\s+al|e\.g|i\.e|vs|Fig|Figs|Eq|Eqs|Tab|Sec|No|Dr|Prof|al)\.\s*$""", re.I)
FIRST_WORD = re.compile(r"""^[\s'"“‘\[(]*(\w+)""")
CJK_START = re.compile(r"^[\s「『（(]*[\u3400-\u9fff]")
MATH_OR_CITE_START = re.compile(r"^[\s(]*(?:\[\[(?:MATH|CITE)_\d+\]\]|\$|\[\d)")


def merge_continuation(previous, current):
    if not previous or not current:
        return
    if previous["block_type"] != "paragraph" or current["block_type"] != "paragraph":
        return
    if previous["section_path"] != current["section_path"]:
        return
    if (previous["page_no"], previous["col_idx"]) == (current["page_no"], current["col_idx"]):
        return
    prev_text = previous["source_text"].rstrip()
    if not prev_text:
        return
    if END_OF_SENTENCE.search(prev_text) and not ABBREVIATION_END.search(prev_text):
        return
    curr_text = current["source_text"].lstrip()
    if not curr_text:
        return
    starts_continuation = False
    if CJK_START.match(curr_text) or MATH_OR_CITE_START.match(curr_text) or prev_text.endswith((",", "-", "–", "—")):
        starts_continuation = True
    elif word := FIRST_WORD.match(curr_text):
        starts_continuation = word[1][0].islower()
    if not starts_continuation:
        return
    group_id = previous["merge_group_id"] or previous["id"]
    previous["merge_group_id"] = group_id
    current["merge_group_id"] = group_id
    current["merge_part"] = previous["merge_part"] + 1

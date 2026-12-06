import re

END_OF_SENTENCE = re.compile(r"""[.?!:;。？！；：][\s'"”’\])}]*$""")
FIRST_WORD = re.compile(r"""^[\s'"“‘\[(]*(\w+)""")
CONTINUATION_WORDS = {"and", "but", "or", "as", "of", "to", "in", "with", "which", "that", "by", "for"}


def merge_continuation(previous, current):
    if not previous or not current:
        return
    if previous["block_type"] != "paragraph" or current["block_type"] != "paragraph":
        return
    if previous["section_path"] != current["section_path"]:
        return
    if (previous["page_no"], previous["col_idx"]) == (current["page_no"], current["col_idx"]):
        return
    if END_OF_SENTENCE.search(previous["source_text"].rstrip()):
        return
    word = FIRST_WORD.match(current["source_text"])
    if not word or not (word[1][0].islower() or word[1].casefold() in CONTINUATION_WORDS):
        return
    group_id = previous["merge_group_id"] or previous["id"]
    previous["merge_group_id"] = group_id
    current["merge_group_id"] = group_id
    current["merge_part"] = previous["merge_part"] + 1

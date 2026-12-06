from datetime import UTC, datetime
import json


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def document_record(row) -> dict:
    result = dict(row)
    result["meta"] = json.loads(result.pop("meta_json"))
    return result


def block_record(row) -> dict:
    result = dict(row)
    result["bbox"] = json.loads(result.pop("bbox_json"))
    result["placeholders"] = json.loads(result.pop("placeholders_json"))
    result["table"] = json.loads(result.pop("table_json") or "null")
    return result


def block_row(block: dict, doc_id: str, timestamp: str) -> tuple:
    table = block.get("table")
    return (
        block["id"], doc_id, block["page_no"], block["order_idx"], block["col_idx"],
        json.dumps(block["bbox"]), block["block_type"], block["section_path"],
        block["source_text"], block["source_md"],
        json.dumps(block["placeholders"], ensure_ascii=False),
        block.get("asset_path"), block.get("merge_group_id"), block.get("merge_part", 0),
        block.get("status", "pending"), json.dumps(table, ensure_ascii=False) if table is not None else None,
        block.get("caption_of"), timestamp,
    )

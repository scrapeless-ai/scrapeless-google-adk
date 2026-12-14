"""Validate and export the US shopping example without relying on model arithmetic."""

import csv
import html
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

QUERY = "travel backpack 30L"
SIZE = re.compile(
    r"\s+(?:size\s+)?(?:\d?x{0,3}[sl]|m)(?:\s*[-/]\s*(?:\d?x{0,3}[sl]|m))?$",
    re.IGNORECASE,
)


def save(path: Path, value: dict) -> None:
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def usd(price) -> Decimal | None:
    if not isinstance(price, str):
        return None
    match = re.fullmatch(
        r"(?:US)?\$\s*(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d\d))?", price.strip()
    )
    if not match:
        return None
    return Decimal(match[1].replace(",", "") + "." + (match[2] or "00"))


def http_link(url) -> bool:
    try:
        parts = urlsplit(url)
        return bool(
            parts.scheme in ("http", "https")
            and parts.hostname
            and not parts.username
            and not re.search(r"[\s<>\\]", url)
        )
    except (TypeError, ValueError, AttributeError):
        return False


def prepare(rows: list) -> list:
    """Retain original row IDs. Only collapse exact copies of a returned record."""
    unique = []
    groups = {}
    seen = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict) or not str(row.get("title") or "").strip():
            continue
        key = json.dumps(
            {k: v for k, v in row.items() if k != "position"}, sort_keys=True
        )
        if key in seen:
            continue
        seen.add(key)
        title = str(row["title"]).strip()
        seller = str(row.get("source") or "").strip()
        base = SIZE.sub("", title).casefold()
        group = (seller.casefold(), base) if seller and base else index
        group_id = groups.setdefault(group, f"G{len(groups) + 1}")
        price = usd(row.get("price"))
        link = row.get("link")
        unique.append(
            {
                "id": f"S{index}",
                "candidate_group": group_id,
                "title": title,
                "seller": seller,
                "price": row.get("price") or "",
                "usd": str(price) if price is not None else "",
                "rating": row.get("rating", ""),
                "reviews": row.get("reviews", ""),
                "link": link if http_link(link) else "",
            }
        )
    return unique


def comparable(rows):
    return [row for row in rows if row["usd"] and row["link"]]


def csv_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_search(folder: Path, args: dict, response: dict) -> list:
    if response.get("status") != "success" or not isinstance(
        response.get("results"), list
    ):
        raise ValueError("Shopping search did not complete.")
    folder.mkdir(parents=True, exist_ok=True)
    save(
        folder / "search.json",
        {
            "captured_at": datetime.now(UTC).isoformat(),
            "args": args,
            "response": response,
        },
    )
    rows = prepare(response["results"])
    if rows:
        with (folder / "listings.csv").open("x", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows({k: csv_value(v) for k, v in row.items()} for row in rows)
    print(
        f"Shopping rows: {len(response['results'])} | After exact duplicates: {len(rows)}"
    )
    for row in rows:
        print(
            row["id"],
            row["candidate_group"],
            row["price"] or "no price",
            "link present" if row["link"] else "no link",
        )
    if len(comparable(rows)) < 2:
        raise ValueError(
            "Need two distinct listings with USD prices and source links. Inspect search.json."
        )
    return rows


def validate_note(note: str, rows: list) -> None:
    ids = set(re.findall(r"\[(S\d+)\]", note))
    if not re.search(r"[a-zA-Z]{3,}", note):
        raise ValueError("The analysis contains no comparison text.")
    valid = {r["id"] for r in comparable(rows)}
    if len(ids) < 2 or not ids.issubset(valid):
        raise ValueError(
            "The analysis must reference at least two valid priced listing IDs."
        )
    if re.search(r"https?://|www\.", note, re.IGNORECASE):
        raise ValueError(
            "The analysis must use listing IDs instead of generated links."
        )
    by_id = {r["id"]: Decimal(r["usd"]) for r in comparable(rows)}
    for line in note.splitlines():
        refs = set(re.findall(r"\[(S\d+)\]", line))
        allowed = {by_id[ref] for ref in refs} if refs else set(by_id.values())
        for value in re.findall(r"\$[\d,.]+", line):
            if usd(value.rstrip(".,")) not in allowed:
                raise ValueError("A price does not match the cited listings.")


def cell(value) -> str:
    return (
        html.escape(str(value or "Unknown"))
        .replace("[", "&#91;")
        .replace("]", "&#93;")
        .replace("|", "&#124;")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def write_report(folder: Path, rows: list, note: str, *, page=None):
    note = note.replace(r"\[", "[").replace(r"\]", "]")
    validate_note(note, rows)
    priced = comparable(rows)
    amounts = [Decimal(r["usd"]) for r in priced]
    lines = [
        "# Shopping comparison",
        "",
        (
            f"{len(priced)} listings with USD prices and links. "
            f"Listed range: ${min(amounts):,.2f} to ${max(amounts):,.2f}. "
            f"Spread: ${max(amounts) - min(amounts):,.2f}."
        ),
        "",
        "| ID | Group | Title | Seller | Price | Listing |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        fields = [
            cell(r[k]) for k in ("id", "candidate_group", "title", "seller", "price")
        ]
        fields.append(f"[Source](<{r['link']}>)" if r["link"] else "Missing")
        lines.append("| " + " | ".join(fields) + " |")
    lines += [
        "",
        "Groups are review hints based on seller and title. Check size, shipping, taxes and stock separately.",
        "",
        "## Model observations",
        "",
        *["> " + cell(line) if line else ">" for line in note.splitlines()],
    ]
    if page:
        lines += [
            "",
            "## Page check",
            "",
            f"{page['id']} - [Supplied page](<{page['url']}>)",
            f"Exact listing title in excerpt: {page['title_match']}. Exact listed price: {page['price_match']}.",
            "Text matches alone do not verify an offer. Inspect page.json.",
        ]
    with (folder / "report.md").open("x", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"Saved {folder / 'report.md'}")

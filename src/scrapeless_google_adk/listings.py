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
LITERS = re.compile(r"\b(\d+(?:\.\d+)?)\s*[-–]?\s*l(?:iters?|itres?)?\b", re.IGNORECASE)
MONEY = re.compile(
    r"(?:US)?\$\s*(\d[\d,.]*)|\bUSD\s*(\d[\d,.]*)|(\d[\d,.]*)\s*(?:USD|dollars?)\b"
    r"|\b(?:price(?:d)?(?: of| at| is)?|costs?|at)\s*:?\s*(\d[\d,.]*)(?!\w)",
    re.IGNORECASE,
)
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


def title_check(query: str, title: str) -> tuple[str, str]:
    """Conservative title evidence for the English US example, not a SKU match."""
    # Parse capacities before splitting words so "40 L" isn't a model number.
    requested = {Decimal(v) for v in LITERS.findall(query)}
    listed = {Decimal(v) for v in LITERS.findall(title)}
    words = re.findall(r"[^\W_]+", LITERS.sub(" ", query.casefold()))
    text = " ".join(re.findall(r"[^\W_]+", title.casefold()))
    terms = set(text.split())
    variant = "unspecified"
    if re.search(r"\b(?:anc|active noise cancell?ation)\b", text) and not re.search(
        r"\b(?:non|no|without) (?:anc|active noise)", text
    ):
        variant = "ANC in title"
    if requested and listed and not listed.issubset(requested):
        return "capacity mismatch or mixed sizes", variant
    if requested and not listed:
        variant = "capacity unverified"
    if not words:
        return "", variant
    if {"airpods", "earbuds", "earphones", "headphones"} & set(words):
        if re.search(
            r"\b(?:cover|skin|sleeve|protector|ear tips?|earhooks?|strap|lanyard)\b",
            text,
        ):
            return "accessory, not earphones", variant
        if re.search(
            r"\b(?:single|left|right|one earbud|earbud only|one piece)\b", text
        ):
            return "possible single earbud", variant
    # Preserve the product name and generation together, even if the brand is omitted.
    for i, word in enumerate(words):
        if word.isdecimal():
            phrase = " ".join(words[max(0, i - 1) : i + 1])
            if f" {phrase} " not in f" {text} ":
                return "model not in title", variant
    # The sample search includes both "backpack" and "ruckpack" listings.
    if "backpack" in words and terms.intersection({"pack", "daypack", "ruckpack"}):
        terms.add("backpack")
    tokens = set(words) - {"for", "the", "and", "with", "new", "buy", "us"}
    if tokens and not tokens.intersection(terms):
        return "product not in title", variant
    if "backpack" in words and "backpack" not in terms:
        return "product not in title", variant
    if "anc" in words and variant == "unspecified":
        return "ANC not established by title", variant
    if re.search(
        r"\b(?:bundle|accessories|refurbished|renewed|used|replacement|open box)\b",
        text,
    ):
        return "bundle, part or condition needs review", variant
    if (
        "case" not in words
        and "case" in terms
        and not re.search(
            r"\bwith (?:a )?(?:usb c )?(?:wireless )?charging case\b", text
        )
    ):
        return "possible case only", variant
    return "", variant


def screen_shopping(tool, args, tool_context, tool_response):
    """ADK callback. Withhold excluded data and preserve the original row numbers."""
    if tool.name == "shopping_search":
        query = args.get("query", "")
        if tool_response.get("status") == "pending":
            tool_context.state["temp:shopping:" + tool_response["task_id"]] = query
    elif tool.name == "search_result" and args.get("shopping"):
        query = tool_context.state.get("temp:shopping:" + args["task_id"])
        if not query:
            return {"status": "error", "error": "Missing original shopping query."}
    else:
        return None
    if tool_response.get("status") != "success":
        return None
    results = []
    for index, row in enumerate(tool_response["results"], 1):
        reason, variant = title_check(query, str(row.get("title") or ""))
        item = {"id": f"S{index}"}
        if reason:
            item["excluded"] = reason
        else:
            # Descriptions can contradict titles or refer to other variants.
            item.update({k: v for k, v in row.items() if k != "snippet"})
            item["variant"] = variant
        results.append(item)
    return {**tool_response, "results": results}


def prepare(rows: list, query: str = "") -> list:
    """Retain original row IDs. Only collapse exact copies of a returned record."""
    unique = []
    groups = {}
    seen = set()
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        if not title and not row.get("excluded"):
            continue
        # Redacted placeholders have no product fields. Keep each for audit.
        key = (
            index
            if row.get("excluded")
            else json.dumps(
                {k: v for k, v in row.items() if k not in ("position", "id")},
                sort_keys=True,
            )
        )
        if key in seen:
            continue
        seen.add(key)
        reason, variant = title_check(query, title)
        reason = row.get("excluded") or reason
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
                "variant": variant,
                "excluded": reason,
                "price": row.get("price") or "",
                "usd": str(price) if price is not None else "",
                "rating": row.get("rating", ""),
                "reviews": row.get("reviews", ""),
                "link": link if http_link(link) else "",
            }
        )
    return unique


def comparable(rows):
    return [row for row in rows if not row["excluded"] and row["usd"] and row["link"]]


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
    rows = prepare(response["results"], args["query"])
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
            row["excluded"] or row["price"] or "no price",
            "link present" if row["link"] else "no link",
        )
    if len(comparable(rows)) < 2:
        raise ValueError(
            "Need two distinct listings with USD prices and source links. Inspect search.json."
        )
    return rows


def evidence_note(rows, note, *, agent=False, show_links=False):
    """Use listing evidence when a generated comparison may overstate capacity."""
    items = [r for r in rows if not r["excluded"]] if show_links else comparable(rows)
    unknown = any(r["variant"] == "capacity unverified" for r in items)
    if not items or not (
        (
            unknown
            and (
                show_links
                or LITERS.search(note)
                or re.search(
                    r"\b(?:capacity|capacities|volume|litres?|liters?)\b",
                    note,
                    re.IGNORECASE,
                )
            )
        )
        or (agent and MONEY.search(note))
    ):
        return note
    lines = ["Listing evidence from titles:"]
    for item in items:
        line = f"[{item['id']}] {item['title']}"
        if item["variant"] == "capacity unverified":
            line += " (capacity unverified)"
        if show_links:
            line += f" | {item['price'] or 'Price unknown'} | {item['link']}"
        lines.append(line)
    return "\n".join(lines)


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
        for amount in MONEY.finditer(line):
            if len(refs) != 1:
                raise ValueError(
                    "Each line with a price must cite exactly one listing."
                )
            value = next(v for v in amount.groups() if v)
            (ref,) = refs
            if usd("$" + value.rstrip(".,")) != by_id[ref]:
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
    note = evidence_note(rows, note)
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
        "| ID | Group | Title | Seller | Version evidence | Price | Listing |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in priced:
        fields = [
            cell(r[k])
            for k in ("id", "candidate_group", "title", "seller", "variant", "price")
        ]
        fields.append(f"[Source](<{r['link']}>)" if r["link"] else "Missing")
        lines.append("| " + " | ".join(fields) + " |")
    lines += [
        "",
        "This range spans screened listings, possibly different versions. Missing variant labels do not establish a standard edition. Groups are review hints based on seller and title. Check size, shipping, taxes and stock separately.",
        "",
        "## Listing evidence"
        if note.startswith("Listing evidence from titles:")
        else "## Model observations",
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

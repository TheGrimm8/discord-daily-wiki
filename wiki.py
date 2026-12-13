"""Reading tables from Wikipedia, Fandom and other MediaWiki wikis."""

import re
from urllib.parse import unquote, urlparse

import requests
from bs4 import BeautifulSoup

from common import USER_AGENT, log


def resolve_page(page):
    """Accept a wiki page URL (Wikipedia, Fandom, any MediaWiki site) or a bare
    Wikipedia title. Returns (site_base, title)."""
    if not page.startswith("http"):
        return "https://en.wikipedia.org", page
    u = urlparse(page)
    host = u.netloc.replace(".m.wikipedia.org", ".wikipedia.org")  # mobile links
    title = ""
    if "/wiki/" in u.path:
        title = u.path.split("/wiki/", 1)[1]
    else:  # e.g. /w/index.php?title=Some_Page
        title = dict(p.split("=", 1) for p in u.query.split("&") if "=" in p).get("title", "")
        if not title:  # other layouts, e.g. /title/Some_Page or /Some_Page
            parts = [p for p in u.path.split("/") if p]
            title = "/".join(parts[1:]) if len(parts) > 1 else (parts[0] if parts else "")
    title = unquote(title).replace("_", " ").strip()
    if not title:
        raise ValueError(f"Couldn't find a page title in {page!r}")
    return f"{u.scheme}://{host}", title


def fetch_page_html(page):
    base, title = resolve_page(page)
    params = {"action": "parse", "page": title, "prop": "text",
              "format": "json", "formatversion": "2", "redirects": "1"}
    last_err = None
    # Wikipedia keeps its API at /w/api.php; Fandom and many others use /api.php
    for api in (f"{base}/w/api.php", f"{base}/api.php"):
        try:
            r = requests.get(api, params=params, headers={"User-Agent": USER_AGENT}, timeout=30)
            if r.status_code == 404:
                last_err = f"{api} returned 404"
                continue
            r.raise_for_status()
            data = r.json()
        except (requests.RequestException, ValueError) as e:
            last_err = f"{api}: {e}"
            continue
        if "error" in data:
            raise RuntimeError(f"Wiki API error: {data['error'].get('info')}")
        text = data["parse"]["text"]
        if isinstance(text, dict):  # older MediaWiki versions
            text = text.get("*", "")
        return base, data["parse"]["title"], text
    raise RuntimeError(f"Couldn't reach a MediaWiki API for {page!r} ({last_err})")


# Data tables on Wikipedia use "wikitable"; Fandom uses "article-table"/"fandom-table".
DATA_TABLE_SELECTOR = "table.wikitable, table.article-table, table.fandom-table, table.sortable"
SKIP_TABLE_CLASSES = {"infobox", "navbox", "metadata", "ambox", "mbox", "sidebar", "vertical-navbox", "toc"}


def find_tables(soup):
    tables = soup.select(DATA_TABLE_SELECTOR)
    if tables:
        return tables
    # Fallback for wikis that don't tag their tables: any non-layout table with a header row
    return [t for t in soup.find_all("table")
            if not SKIP_TABLE_CLASSES & set(t.get("class", []))
            and t.find("th") and len(t.find_all("tr")) > 2
            and not t.find_parent("table")]


def clean_cell(cell):
    """Visible text of a cell, without footnote markers or hidden sort keys."""
    for junk in cell.select("sup.reference, style, .sortkey, .reference, [style*='display:none']"):
        junk.decompose()
    text = cell.get_text(" ", strip=True)
    text = re.sub(r"\[\s*(\d+|[a-z]|citation needed|note \d+)\s*\]", "", text)
    text = re.sub(r"\s+([,.;:)%])", r"\1", text)
    text = re.sub(r"([(])\s+", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def table_to_grid(table):
    """Expand rowspan/colspan into a rectangular grid of (cell_tag, is_header)."""
    grid, pending = [], {}  # pending[(row, col)] = cell carried down by rowspan
    rows = table.find_all("tr")
    for r, tr in enumerate(rows):
        row, c = [], 0
        cells = tr.find_all(["th", "td"], recursive=False)
        it = iter(cells)
        while True:
            if (r, c) in pending:
                row.append(pending.pop((r, c)))
                c += 1
                continue
            cell = next(it, None)
            if cell is None:
                break
            span_c = int(re.sub(r"\D", "", cell.get("colspan", "1")) or 1)
            span_r = int(re.sub(r"\D", "", cell.get("rowspan", "1")) or 1)
            entry = (cell, cell.name == "th")
            for dc in range(span_c):
                row.append(entry)
                for dr in range(1, span_r):
                    pending[(r + dr, c + dc)] = entry
            c += span_c
        # leftover rowspans past the last real cell
        while (r, c) in pending:
            row.append(pending.pop((r, c)))
            c += 1
        grid.append(row)
    return grid


def select_tables(spec, count):
    """Turn a table selection like "3", "0-25", "0,2,5" or "all" into table numbers."""
    spec = spec.strip().lower()
    if spec == "all":
        return list(range(count))
    picked = []
    for part in re.split(r"\s*,\s*", spec):
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", part) or re.fullmatch(r"(\d+)", part)
        if not m:
            raise RuntimeError(f"Tables {spec!r} isn't valid - use a number, a range like 0-25, "
                               "a list like 0,2,5, or all")
        lo = int(m.group(1))
        hi = int(m.group(2)) if m.lastindex == 2 else lo
        if hi >= count:
            raise RuntimeError(f"Tables {spec!r} asks for table {hi} but the page only has "
                               f"{count} data table(s) (numbered 0-{count - 1})")
        picked += [i for i in range(min(lo, hi), max(lo, hi) + 1) if i not in picked]
    return picked


def extract_rows(html, base_url, table_spec, title_column=""):
    """Rows from every selected table, pooled together. Each row remembers its
    own table's column headers. Returns (headers of the first table, rows)."""
    soup = BeautifulSoup(html, "html.parser")
    tables = find_tables(soup)
    if not tables:
        raise RuntimeError("No data tables found on that page")
    indexes = select_tables(str(table_spec), len(tables))
    all_rows, first_headers, problems = [], None, []
    for i in indexes:
        try:
            headers, rows = parse_table(tables[i], base_url, title_column)
        except RuntimeError as e:
            if len(indexes) == 1:
                raise
            problems.append(f"table {i}: {e}")
            continue
        first_headers = first_headers or headers
        all_rows += rows
    if problems:
        log(f"Skipped {len(problems)} table(s) with no readable rows ({'; '.join(problems)[:300]})")
    if not all_rows:
        raise RuntimeError("None of the selected tables had readable rows")
    return first_headers, all_rows


ARTICLE_HREF = re.compile(r"^/wiki/[^:?#]+(#[^?]*)?$")


def title_link(cell, title_text, base_url):
    """The article link for a row: a link *in the title cell* that has visible
    text. Skips flag icons and images (they usually link to a country) and
    footnotes. If the title cell has no link, the row gets no link at all,
    rather than borrowing one from another column."""
    if cell is None:
        return None
    candidates = []
    for a in cell.find_all("a", href=ARTICLE_HREF):
        if a.find_parent("sup") or a.find_parent(class_="reference"):
            continue
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True))
        if text:
            candidates.append((text, a["href"]))
    if not candidates:
        return None
    wanted = title_text.strip().lower()
    exact = [h for t, h in candidates if t.lower() == wanted]
    return base_url + (exact[0] if exact else candidates[0][1])


def parse_table(table, base_url, title_column=""):
    grid = table_to_grid(table)

    # Header = last all-<th> row before the data starts (handles 2-row headers)
    headers, data_start = None, 0
    for i, row in enumerate(grid):
        if row and all(is_th for _, is_th in row):
            headers, data_start = [clean_cell(cell.__copy__()) for cell, _ in row], i + 1
        elif headers is not None:
            break
    if headers is None:
        headers = [f"Column {i + 1}" for i in range(max(len(r) for r in grid))]
    headers = [h or f"Column {i + 1}" for i, h in enumerate(headers)]

    rows = []
    for row in grid[data_start:]:
        if not any(not is_th for _, is_th in row):
            continue  # a sub-header row in the middle of the table
        values, cells, image = {}, {}, None
        for i, (cell, _) in enumerate(row):
            name = headers[i] if i < len(headers) else f"Column {i + 1}"
            if name in values:
                continue
            cells[name] = cell
            if image is None:
                img = cell.find("img")
                if img and img.get("src") and int(img.get("width", "0") or 0) >= 40:
                    src = img["src"]
                    image = "https:" + src if src.startswith("//") else src
            values[name] = clean_cell(cell.__copy__())
        if any(values.values()):
            title_name = title_column if title_column in values else headers[0]
            link = title_link(cells.get(title_name), values.get(title_name, ""), base_url)
            rows.append({"values": values, "link": link, "image": image, "headers": headers})
    if not rows:
        raise RuntimeError("Table was found but no data rows could be read from it")
    return headers, rows


def compress_indexes(indexes):
    """[0,1,2,5,7,8] -> "0-2,5,7-8" """
    out, run = [], []
    for i in sorted(set(indexes)):
        if run and i == run[-1] + 1:
            run.append(i)
            continue
        if run:
            out.append(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}")
        run = [i]
    if run:
        out.append(str(run[0]) if len(run) == 1 else f"{run[0]}-{run[-1]}")
    return ",".join(out)


def describe_tables(page, title_column=""):
    """Everything the table picker needs: each table's heading, size, columns and
    a sample row, plus runs of neighbouring tables that share the same columns."""
    base, page_title, html = fetch_page_html(page)
    tables = find_tables(BeautifulSoup(html, "html.parser"))
    info, total = [], 0
    for i, t in enumerate(tables):
        cap = t.find("caption")
        heading = t.find_previous(["h2", "h3", "h4"])
        where = clean_cell(cap.__copy__()) if cap else (clean_cell(heading.__copy__()) if heading else "")
        try:
            headers, rows = parse_table(t, base, title_column)
            first = rows[0]["values"]
            info.append({"index": i, "heading": where, "rows": len(rows), "columns": headers,
                         "sample": [first.get(h, "") for h in headers][:6], "error": None})
            total += len(rows)
        except RuntimeError as e:
            info.append({"index": i, "heading": where, "rows": 0, "columns": [],
                         "sample": [], "error": str(e)})
    groups, start = [], 0
    for i in range(1, len(info) + 1):
        if i == len(info) or info[i]["columns"] != info[start]["columns"]:
            if info[start]["columns"] and i - start > 1:
                groups.append({"from": start, "to": i - 1,
                               "rows": sum(t["rows"] for t in info[start:i]),
                               "columns": info[start]["columns"]})
            start = i
    return {"title": page_title, "url": f"{base}/wiki/{page_title.replace(' ', '_')}",
            "tables": info, "groups": groups, "total_rows": total}

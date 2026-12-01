import time

from ddgs import DDGS


def web_search(query: str, max_results: int = 5) -> str:
    """Search the web and return a formatted summary of results."""
    results, error = [], None
    for attempt in range(2):  # the search service occasionally comes back empty; one retry usually fixes it
        try:
            results = DDGS().text(query, max_results=max_results, region="us-en")
        except Exception as e:
            error = e
        if results:
            break
        time.sleep(1)
    if error and not results:
        return f"Web search failed ({error}). Try again in a moment."

    if not results:
        return "No results found."

    lines = []
    for i, r in enumerate(results, 1):
        lines.append(f"{i}. {r['title']}")
        lines.append(f"   {r['href']}")
        lines.append(f"   {r['body']}")
        lines.append("")

    return "\n".join(lines).strip()


def read_web_page(url: str) -> str:
    """The readable text of a public web page (a real browser for pages that need JavaScript)."""
    import ipaddress
    import socket
    import urllib.parse

    from team import standing

    url = (url or "").strip()
    host = urllib.parse.urlparse(url).hostname or ""
    if not url.startswith(("http://", "https://")) or not host:
        return "Give the page's full link (starting with https://)."
    try:  # public pages only: never this PC or the home network (the dashboard, the router)
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None)}
    except OSError:
        return f"Couldn't find {host}."
    if host == "localhost" or any(not ipaddress.ip_address(a.split("%")[0]).is_global for a in addresses):
        return "That address is on this PC or the home network, which I don't read."
    try:
        return standing._page_text(url)
    except Exception as e:
        return f"Couldn't read that page ({e})."


TOOLS = [{
    "name": "read_web_page",
    "description": "Read a public web page (an airline or hotel page, a listing, an article, a search result) and "
                   "get its text, to check prices, details and links. Pages that need JavaScript are opened in a "
                   "real browser. Read only: it never signs in, fills in forms or books anything.",
    "input_schema": {"type": "object", "properties": {"url": {"type": "string", "description": "The full https:// link"}},
                     "required": ["url"]},
}]
TOOL_MAP = {"read_web_page": read_web_page}

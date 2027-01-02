"""Plain-text emails. The report's words are never changed, only its Markdown marks."""
import html
import re
import unicodedata

MAX_BYTES = 32 * 1024
# reason: (short form for the subject, full sentence)
REASONS = {
    "no_release": ("no press release", "the filing has no stored press release, or only a notice that results are out."),
    "unclear_release": ("unclear press release", "it was not clear which document is the earnings release."),
    "no_previous_release": ("no previous release", "there is no earlier earnings release stored to compare it with."),
    "release_too_big": ("release too big", "one of the two releases is too big to read."),
    "unreadable_release": ("unreadable release", "one of the two releases could not be read."),
    "monthly_cap": ("monthly limit reached", "another report could go over this month's spending limit. "
                    "It will not be written later by itself."),
    "agent_blocked": ("agent could not read it", "the agent said it could not read the releases."),
    "run_failed": ("run failed", "writing the report failed twice."),
    "classifier_failed": ("check failed", "checking what kind of document was filed failed twice."),
}
HEADING = re.compile(r"## .* \((?P<ticker>[^()]+)\) (?P<period>Q[1-4] FY[0-9]{4}) — \W*(?P<reading>Positive|Neutral|Negative)")
# A backslash means the character came from the report's text, so it is not a mark.
LINK = re.compile(r"(?<!\\)\[([^\[\]\\]+)\]\((https://www\.sec\.gov/[^()\s]+)\)")
TITLE = re.compile(r"\*\*([^*\\]+):\*\* ")


def _unescape(text):
    return html.unescape(re.sub(r"\\([\\*_`\[\]#|~!])", r"\1", text))


def plain(markdown):
    """Turn the saved report into plain text: titles on their own line, links at the end."""
    paragraphs, links = [], []
    for block in markdown.strip().split("\n\n"):
        links += LINK.findall(block)
        block = LINK.sub(r"\1", block).removeprefix("## ")
        if title := TITLE.match(block):
            block = title[1].upper() + "\n" + block[title.end():]
        elif block.startswith("*") and block.endswith("*"):
            block = block[1:-1]
        paragraphs.append(_unescape(block))
    if links:
        paragraphs.append("\n".join(f"{label.capitalize()} release: {url}" for label, url in links))
    text = "\n\n".join(paragraphs)
    return "".join(c for c in text if c == "\n" or unicodedata.category(c) != "Cc")


def format_email(event, report=None):
    """Subject and body. A report is required when, and only when, the event says one is ready."""
    filing = event["filing"]
    ticker = filing["ticker"]
    if (event["status"] == "ready") != (report is not None):
        raise ValueError("Report text does not match the event status")
    if report is not None:
        heading = HEADING.match(report)
        if heading and heading["ticker"] == ticker:
            subject = f"{ticker} {heading['period']}: {heading['reading']}"
        else:
            subject = f"{ticker}: earnings report"
        body = plain(report)
    else:
        short, sentence = REASONS[event["reason"]]
        failed = event["status"] == "failed"
        subject = f"{ticker}: report failed ({short})" if failed else f"{ticker}: no report ({short})"
        body = (f"{filing['company_name']} ({ticker}) filed an earnings 8-K, but no report was written.\n"
                f"Reason: {sentence}\n\nFiling: {event['filing_url']}")
    if len(body.encode("utf-8")) > MAX_BYTES:
        raise ValueError("Formatted email exceeds size limit")
    return subject, body

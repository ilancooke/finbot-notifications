"""Plain-text factual alerts. No model calls, estimates or investment interpretation."""
from .config import timestamp, utc_text


def period(row):
    return f"FY{row['fiscal_year']} " + (f"Q{row['fiscal_quarter']}" if row["period_type"] == "quarterly" else "annual")


def format_email(event, prepared_at):
    issuer, source = event["issuer"], event["source"]
    observations = event["extraction"]["reported_diluted_eps"] + event["extraction"]["adjusted_diluted_eps"]
    periods = sorted({period(row) for row in observations})
    subject = f"{issuer['ticker']} | {', '.join(periods)} | Earnings extracted"
    if len(subject.encode("utf-8")) > 99:
        subject = f"{issuer['ticker']} | Earnings extracted"
    accession = source["filing_id"]
    link = f"https://www.sec.gov/Archives/edgar/data/{int(issuer['cik'])}/{accession.replace('-', '')}/{accession}-index.html"
    lines = [f"{issuer['ticker']} — {issuer['company_name']}", ""]
    for key, label in (("reported_diluted_eps", "Reported diluted EPS"), ("adjusted_diluted_eps", "Adjusted diluted EPS")):
        rows = event["extraction"][key]
        lines.extend([f"{label}: {row['value']} {row['currency']} ({period(row)})" for row in rows] or [f"{label}: not extracted"])
    lines += ["", f"Filing: {source['form_type']} | {accession}", f"SEC filing: {link}", "", "Timestamps (UTC):",
              f"SEC acceptance: {source['filed_at']}",
              (f"Finbot discovery (first observed on EDGAR): {source['discovered_at']}" if "discovered_at" in source
               else "Finbot discovery: unavailable in this event."),
              f"Documents ready: {source['ready_at']}",
              f"Extraction started: {event['extraction_started_at']}", f"Extraction completed: {event['extraction_completed_at']}",
              f"Earnings event created: {event['created_at']}", f"Notification prepared: {utc_text(prepared_at)}",
              "SNS acceptance is recorded separately; inbox arrival is measured manually.",
              "", f"Ready to extraction complete: {(timestamp(event['extraction_completed_at']) - timestamp(source['ready_at'])).total_seconds():.3f} seconds",
              f"Event ID: {event['event_id']}", f"Snapshot ID: {source['snapshot_id']}",
              f"Run: {event['processing']['run_id']} | Config: {event['processing']['extraction_config_version']}",
              "", "Extracted facts for human review. Share denomination is unspecified by the source event."]
    body = "\n".join(lines)
    if len(body.encode("utf-8")) > 32 * 1024:
        raise ValueError("Formatted alert exceeds size limit")
    return subject, body

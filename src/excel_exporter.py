from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
from typing import Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from src.filter_and_rank import format_freshness_label
from src.models import JobListing, SearchCriteria, SourceStatus

IST = timezone(timedelta(hours=5, minutes=30))


def _safe_url(url: str) -> str:
    clean = (url or "").strip()
    if clean.startswith(("http://", "https://")):
        return clean
    if clean:
        return f"https://{clean}"
    return ""


def _write_jobs_sheet(
    ws,
    rows_with_reasons: Iterable[tuple[JobListing, str]],
    include_reason_col: bool,
    header_color: str = "1E3A5F",
) -> int:
    headers = [
        "#",
        "Title",
        "Designation",
        "Company Name",
        "Job Description",
        "Apply Link",
        "Location (India)",
        "Experience",
        "Matched Skills",
        "Relevance %",
        "Source",
        "Posted (Fresh -> Old)",
    ]
    if include_reason_col:
        headers.append("Filter Reason")
<<<<<<< HEAD
=======
    headers.append("HR Email / Contact")
>>>>>>> main

    header_fill = PatternFill(start_color=header_color, end_color=header_color, fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    alt_fill = PatternFill(start_color="F5F8FC", end_color="F5F8FC", fill_type="solid")
    link_font = Font(name="Calibri", size=10, color="0563C1", underline="single")
    body_font = Font(name="Calibri", size=10, color="1F2937")
    bold_font = Font(name="Calibri", size=10, bold=True, color="111827")
    thin_side = Side(style="thin", color="D1D5DB")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ws.append(headers)
    ws.row_dimensions[1].height = 28
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = cell_border

    count = 0
    for idx, (job, reason) in enumerate(rows_with_reasons, start=1):
        count = idx
        row_num = idx + 1
        freshness = format_freshness_label(job.posted_at, job.posted_raw)
        designation = job.designation or job.title
        apply_url = _safe_url(job.apply_link)
        exp_display = job.experience_text or (
            f"{int(job.min_exp)}-{int(job.max_exp)} yrs"
            if job.min_exp is not None and job.max_exp is not None
            else "Not specified"
        )
        desc_short = (job.description or "")[:900]
        skills_str = ", ".join(job.matched_skills) if job.matched_skills else "-"

        row_values = [
            idx,
            job.title,
            designation,
            job.company,
            desc_short,
            apply_url or "N/A",
            job.location or "India",
            exp_display,
            skills_str,
            job.relevance_score,
            job.source,
            freshness,
        ]
        if include_reason_col:
            row_values.append(reason or "Unmatched")
<<<<<<< HEAD
=======
        row_values.append(job.hr_contact or "-")
>>>>>>> main

        ws.append(row_values)
        ws.row_dimensions[row_num].height = 46

        use_alt = idx % 2 == 0
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_num, column=col_idx)
            cell.border = cell_border
            if use_alt:
                cell.fill = alt_fill

            if col_idx in {1, 10}:
                cell.font = body_font
                cell.alignment = Alignment(horizontal="center", vertical="top")
            elif col_idx in {2, 4}:
                cell.font = bold_font
                cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            elif col_idx == 6 and apply_url:
                cell.hyperlink = apply_url
                cell.value = apply_url
                cell.font = link_font
                cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=False)
            else:
                cell.font = body_font
                cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

    col_widths = [6, 30, 26, 22, 52, 42, 22, 14, 28, 12, 22, 20]
    if include_reason_col:
        col_widths.append(30)
<<<<<<< HEAD
=======
    col_widths.append(34)
>>>>>>> main
    for col_idx, width in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width

    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, count + 1)}"
    return count


def export_jobs_to_excel(
    jobs: list[JobListing],
    criteria: SearchCriteria,
    source_statuses: list[SourceStatus],
    output_dir: str | Path = "output",
    total_raw_fetched: int = 0,
    unmatched_jobs: list[tuple[JobListing, str]] | None = None,
    file_prefix: str = "india_jobs",
    latest_filename: str = "latest_india_jobs.xlsx",
    fixed_filename: str | None = None,
) -> Path:
    """Create one formatted Excel workbook with Matched Jobs, Unmatched/Unfiltered Jobs, and Summary sheets."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    now_ist = datetime.now(IST)
    filename = fixed_filename or f"{file_prefix}_{now_ist.strftime('%Y-%m-%d_%H%M%S')}.xlsx"
    target_file = out_path / filename

    wb = Workbook()
    ws_matched = wb.active
    ws_matched.title = "India Jobs"
    _write_jobs_sheet(ws_matched, [(j, "") for j in jobs], include_reason_col=False, header_color="1E3A5F")

    # Sheet 2: Unfiltered / Unmatched Jobs inside the SAME Excel workbook
    unmatched_list = unmatched_jobs or []
    ws_unmatched = wb.create_sheet(title="Unmatched & Unfiltered Jobs")
    _write_jobs_sheet(ws_unmatched, unmatched_list, include_reason_col=True, header_color="4B5563")

    # Sheet 3: Search Summary & Source Diagnostics
    summary_ws = wb.create_sheet(title="Search Summary")
    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="1F2937")
    bold_font = Font(name="Calibri", size=10, bold=True, color="111827")

    summary_rows = [
        ("Generated At (IST)", now_ist.strftime("%Y-%m-%d %H:%M:%S IST")),
        ("Keywords", ", ".join(criteria.keywords) or "-"),
        ("Target Location", criteria.location),
        ("Target Experience (Years)", criteria.experience_years),
        ("Extracted Resume Skills", ", ".join(criteria.resume_skills) or "None uploaded"),
        ("Total Raw Jobs Scanned", total_raw_fetched),
        ("Filtered India Jobs Matched", len(jobs)),
        ("Unmatched & Unfiltered Jobs Stored", len(unmatched_list)),
        ("Sort Order", "Freshest to Oldest (then Relevance %)"),
    ]
    for r_idx, (k, v) in enumerate(summary_rows, start=1):
        c1 = summary_ws.cell(row=r_idx, column=1, value=k)
        c2 = summary_ws.cell(row=r_idx, column=2, value=v)
        c1.font = bold_font
        c2.font = body_font

    start_row = len(summary_rows) + 3
    src_headers = ["Source", "Fetched Count", "Status", "Notes"]
    for c_idx, h in enumerate(src_headers, start=1):
        cell = summary_ws.cell(row=start_row, column=c_idx, value=h)
        cell.fill = header_fill
        cell.font = header_font

    for offset, st in enumerate(source_statuses, start=1):
        r = start_row + offset
        summary_ws.cell(row=r, column=1, value=st.source)
        summary_ws.cell(row=r, column=2, value=st.fetched_count)
        summary_ws.cell(row=r, column=3, value=st.status)
        summary_ws.cell(row=r, column=4, value=st.message)

    summary_ws.column_dimensions["A"].width = 36
    summary_ws.column_dimensions["B"].width = 45
    summary_ws.column_dimensions["C"].width = 16
    summary_ws.column_dimensions["D"].width = 65

    wb.save(target_file)

    latest_file = out_path / latest_filename
    shutil.copyfile(target_file, latest_file)
    return target_file
<<<<<<< HEAD
=======


def export_hr_contacts_to_excel(
    hr_rows: list[dict],
    output_dir: str | Path = "output",
    latest_filename: str = "latest_naukri_hr_contacts.xlsx",
) -> Path:
    """Export stored HR emails/contacts and hiring profile flags into a formatted Excel workbook."""
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    now_ist = datetime.now(IST)
    target_file = out_path / f"hr_contacts_{now_ist.strftime('%Y-%m-%d_%H%M%S')}.xlsx"

    wb = Workbook()
    ws = wb.active
    ws.title = "HR Contacts"

    headers = [
        "#",
        "HR Name",
        "HR Email",
        "Phone / Contact",
        "Company Name",
        "Hiring Profile (Flag)",
        "Job Title",
        "Location",
        "Source",
        "Job Apply Link",
        "Last Seen (IST)",
    ]
    header_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    alt_fill = PatternFill(start_color="F5F8FC", end_color="F5F8FC", fill_type="solid")
    link_font = Font(name="Calibri", size=10, color="0563C1", underline="single")
    body_font = Font(name="Calibri", size=10, color="1F2937")
    bold_font = Font(name="Calibri", size=10, bold=True, color="111827")
    thin_side = Side(style="thin", color="D1D5DB")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    ws.append(headers)
    ws.row_dimensions[1].height = 28
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = cell_border

    profile_counts: dict[str, int] = {}
    for idx, row in enumerate(hr_rows, start=1):
        row_num = idx + 1
        apply_url = _safe_url(str(row.get("apply_link") or ""))
        profile_flag = str(row.get("hiring_profile") or "General Hiring")
        for p in profile_flag.split(","):
            p_clean = p.strip()
            if p_clean:
                profile_counts[p_clean] = profile_counts.get(p_clean, 0) + 1

        last_seen_raw = str(row.get("last_seen_at") or "")
        last_seen_disp = last_seen_raw
        if last_seen_raw:
            try:
                dt = datetime.fromisoformat(last_seen_raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                last_seen_disp = dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")
            except ValueError:
                pass

        ws.append(
            [
                idx,
                row.get("hr_name") or "-",
                row.get("email") or "-",
                row.get("phone") or "-",
                row.get("company_name") or "-",
                profile_flag,
                row.get("job_title") or "-",
                row.get("location") or "India",
                row.get("source") or "Naukri.com",
                apply_url or "-",
                last_seen_disp or "-",
            ]
        )
        ws.row_dimensions[row_num].height = 32
        use_alt = idx % 2 == 0
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_num, column=col_idx)
            cell.border = cell_border
            if use_alt:
                cell.fill = alt_fill
            if col_idx == 1:
                cell.font = body_font
                cell.alignment = Alignment(horizontal="center", vertical="top")
            elif col_idx in {5, 6}:
                cell.font = bold_font
                cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)
            elif col_idx == 10 and apply_url:
                cell.hyperlink = apply_url
                cell.value = apply_url
                cell.font = link_font
                cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=False)
            else:
                cell.font = body_font
                cell.alignment = Alignment(horizontal="left", vertical="top", wrap_text=True)

    widths = [6, 22, 30, 18, 24, 28, 30, 18, 22, 40, 20]
    for col_idx, width in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(col_idx)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, len(hr_rows) + 1)}"

    # Sheet 2: Summary grouped by Hiring Profile Flag
    summary_ws = wb.create_sheet(title="Hiring Profile Summary")
    for c_idx, title in enumerate(["Hiring Profile (Flag)", "HR Contacts Count"], start=1):
        cell = summary_ws.cell(row=1, column=c_idx, value=title)
        cell.fill = header_fill
        cell.font = header_font
    for r_idx, (prof, cnt) in enumerate(sorted(profile_counts.items(), key=lambda x: (-x[1], x[0])), start=2):
        summary_ws.cell(row=r_idx, column=1, value=prof).font = bold_font
        summary_ws.cell(row=r_idx, column=2, value=cnt).font = body_font
    summary_ws.column_dimensions["A"].width = 36
    summary_ws.column_dimensions["B"].width = 22

    wb.save(target_file)
    latest_file = out_path / latest_filename
    shutil.copyfile(target_file, latest_file)
    return target_file
>>>>>>> main

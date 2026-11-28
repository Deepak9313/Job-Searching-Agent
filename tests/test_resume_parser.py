from pathlib import Path
from docx import Document

from src.resume_parser import extract_experience_hint, extract_skills_from_text, parse_resume


def test_extract_skills_from_text_prioritizes_skills_section():
    resume_text = """
    John Doe
    Senior Software Engineer with 4+ years of experience building scalable APIs.

    Technical Skills:
    Python, FastAPI, PostgreSQL, Docker, Kubernetes, AWS, React, C++

    Experience:
    Built microservices in Python and deployed on AWS EKS using Docker.
    """
    skills = extract_skills_from_text(resume_text)
    assert "Python" in skills
    assert "FastAPI" in skills
    assert "Kubernetes" in skills
    assert "PostgreSQL" in skills
    assert "AWS" in skills
    assert "C++" in skills
    assert extract_experience_hint(resume_text) == 4.0


def test_parse_docx_resume(tmp_path: Path):
    docx_file = tmp_path / "sample_resume.docx"
    doc = Document()
    doc.add_paragraph("Jane Smith - Backend Developer (3 years of experience)")
    doc.add_paragraph("Skills: Python, Django, Redis, Kafka, Git")
    doc.save(docx_file)

    parsed = parse_resume(docx_file)
    assert "Python" in parsed["skills"]
    assert "Django" in parsed["skills"]
    assert "Redis" in parsed["skills"]
    assert "Kafka" in parsed["skills"]
    assert parsed["experience_hint"] == 3.0

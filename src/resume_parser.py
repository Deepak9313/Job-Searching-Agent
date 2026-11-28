from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable

from pypdf import PdfReader
from docx import Document

# Canonical skill -> list of regex patterns / aliases
SKILL_TAXONOMY: dict[str, list[str]] = {
    # Languages
    "Python": [r"\bpython\b", r"\bpython3\b"],
    "Java": [r"\bjava\b", r"\bjava\s*(?:8|11|17|21)\b"],
    "JavaScript": [r"\bjavascript\b", r"\bjs\b", r"\becmascript\b"],
    "TypeScript": [r"\btypescript\b", r"\bts\b"],
    "Go": [r"\bgolang\b", r"\bgo\s+language\b"],
    "Rust": [r"\brust\b"],
    "C++": [r"c\+\+", r"\bcpp\b"],
    "C#": [r"c#", r"\bcsharp\b"],
    "C": [r"(?<![a-zA-Z0-9])c(?![a-zA-Z0-9+#\.])"],
    "Kotlin": [r"\bkotlin\b"],
    "Swift": [r"\bswift\b"],
    "Scala": [r"\bscala\b"],
    "Ruby": [r"\bruby\b", r"\bruby\s+on\s+rails\b"],
    "PHP": [r"\bphp\b", r"\blaravel\b"],
    "SQL": [r"\bsql\b", r"\bt-sql\b", r"\bpl/sql\b"],
    "R": [r"\br\s+programming\b", r"\brstudio\b"],
    "Bash": [r"\bbash\b", r"\bshell\s+scripting\b"],
    "PowerShell": [r"\bpowershell\b"],
    # Frontend
    "React": [r"\breact\b", r"\breact\.?js\b"],
    "Next.js": [r"\bnext\.?js\b"],
    "Angular": [r"\bangular\b", r"\bangularjs\b"],
    "Vue.js": [r"\bvue\b", r"\bvue\.?js\b"],
    "Redux": [r"\bredux\b"],
    "HTML": [r"\bhtml5?\b"],
    "CSS": [r"\bcss3?\b"],
    "Tailwind CSS": [r"\btailwind\b", r"\btailwind\s*css\b"],
    # Backend & Architecture
    "Node.js": [r"\bnode\.?js\b", r"\bnodejs\b"],
    "Express.js": [r"\bexpress\.?js\b", r"\bexpress\b"],
    "NestJS": [r"\bnest\.?js\b", r"\bnestjs\b"],
    "FastAPI": [r"\bfastapi\b"],
    "Django": [r"\bdjango\b"],
    "Flask": [r"\bflask\b"],
    "Spring Boot": [r"\bspring\s*boot\b", r"\bspring\s*framework\b"],
    ".NET": [r"\.net\b", r"\bdot\s*net\b", r"\basp\.net\b"],
    "REST API": [r"\brest\s*apis?\b", r"\brestful\b"],
    "GraphQL": [r"\bgraphql\b"],
    "gRPC": [r"\bgrpc\b"],
    "Microservices": [r"\bmicroservices?\b"],
    "Kafka": [r"\bkafka\b", r"\bapache\s+kafka\b"],
    "RabbitMQ": [r"\brabbitmq\b"],
    "Celery": [r"\bcelery\b"],
    "System Design": [r"\bsystem\s+design\b", r"\bhigh\s+level\s+design\b"],
    # Cloud & DevOps
    "AWS": [r"\baws\b", r"\bamazon\s+web\s+services\b", r"\bec2\b", r"\bs3\b", r"\blambda\b"],
    "Azure": [r"\bazure\b", r"\bmicrosoft\s+azure\b"],
    "GCP": [r"\bgcp\b", r"\bgoogle\s+cloud\b"],
    "Docker": [r"\bdocker\b"],
    "Kubernetes": [r"\bkubernetes\b", r"\bk8s\b"],
    "Terraform": [r"\bterraform\b"],
    "Ansible": [r"\bansible\b"],
    "Jenkins": [r"\bjenkins\b"],
    "GitHub Actions": [r"\bgithub\s+actions\b"],
    "CI/CD": [r"\bci/cd\b", r"\bci-cd\b"],
    "Linux": [r"\blinux\b", r"\bubuntu\b"],
    "Prometheus": [r"\bprometheus\b"],
    "Grafana": [r"\bgrafana\b"],
    "Helm": [r"\bhelm\b"],
    # Data, AI & ML
    "Machine Learning": [r"\bmachine\s+learning\b"],
    "Deep Learning": [r"\bdeep\s+learning\b"],
    "NLP": [r"\bnlp\b", r"\bnatural\s+language\s+processing\b"],
    "LLM": [r"\bllms?\b", r"\blarge\s+language\s+models?\b"],
    "Generative AI": [r"\bgenerative\s+ai\b", r"\bgen\s*ai\b", r"\bgenai\b"],
    "LangChain": [r"\blangchain\b", r"\blanggraph\b"],
    "RAG": [r"\brag\b", r"\bretrieval\s+augmented\s+generation\b"],
    "PyTorch": [r"\bpytorch\b"],
    "TensorFlow": [r"\btensorflow\b"],
    "Scikit-learn": [r"\bscikit-learn\b", r"\bsklearn\b"],
    "Pandas": [r"\bpandas\b"],
    "NumPy": [r"\bnumpy\b"],
    "PySpark": [r"\bpyspark\b"],
    "Apache Spark": [r"\bapache\s+spark\b", r"\bspark\b"],
    "Airflow": [r"\bairflow\b", r"\bapache\s+airflow\b"],
    "dbt": [r"\bdbt\b"],
    "Snowflake": [r"\bsnowflake\b"],
    "Databricks": [r"\bdatabricks\b"],
    "BigQuery": [r"\bbigquery\b"],
    "Power BI": [r"\bpower\s*bi\b"],
    "Tableau": [r"\btableau\b"],
    "ETL": [r"\betl\b", r"\belt\b"],
    # Databases
    "PostgreSQL": [r"\bpostgresql\b", r"\bpostgres\b"],
    "MySQL": [r"\bmysql\b"],
    "MongoDB": [r"\bmongodb\b", r"\bmongo\b"],
    "Redis": [r"\bredis\b"],
    "Elasticsearch": [r"\belasticsearch\b"],
    "Cassandra": [r"\bcassandra\b"],
    "DynamoDB": [r"\bdynamodb\b"],
    "Oracle": [r"\boracle\s*(?:db|database)?\b"],
    # QA, Mobile, Product, Enterprise
    "Selenium": [r"\bselenium\b"],
    "Playwright": [r"\bplaywright\b"],
    "Cypress": [r"\bcypress\b"],
    "Pytest": [r"\bpytest\b"],
    "JUnit": [r"\bjunit\b"],
    "Android": [r"\bandroid\b"],
    "iOS": [r"\bios\b"],
    "React Native": [r"\breact\s+native\b"],
    "Flutter": [r"\bflutter\b"],
    "Git": [r"\bgit\b", r"\bgithub\b", r"\bgitlab\b"],
    "Jira": [r"\bjira\b"],
    "Agile": [r"\bagile\b", r"\bscrum\b"],
    "Product Management": [r"\bproduct\s+management\b", r"\broadmap\b"],
    "Salesforce": [r"\bsalesforce\b", r"\bapex\b"],
    "SAP": [r"\bsap\b", r"\bsap\s+hana\b", r"\babap\b"],
    "ServiceNow": [r"\bservicenow\b"],
    "Data Structures & Algorithms": [r"\bdata\s+structures\b", r"\balgorithms\b", r"\bdsa\b"],
    "OAuth2": [r"\boauth2?\b", r"\bjwt\b"],
}

_COMPILED_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    skill: [re.compile(pat, re.IGNORECASE) for pat in patterns]
    for skill, patterns in SKILL_TAXONOMY.items()
}

_SKILL_SECTION_RE = re.compile(
    r"(?im)^\s*(?:technical\s+skills|core\s+skills|key\s+skills|skills|competencies|technologies|tech\s+stack)\s*[:\-]?\s*$"
)
_OTHER_SECTION_RE = re.compile(
    r"(?im)^\s*(?:experience|work\s+experience|employment|education|projects|certifications|achievements|summary|profile)\s*[:\-]?\s*$"
)


def extract_text_from_resume(file_path: str | Path) -> str:
    """Read raw text from PDF, DOCX, TXT, or MD resume files."""
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Resume file not found: {path}")

    suffix = path.suffix.lower()
    if suffix == ".pdf":
        reader = PdfReader(str(path))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n".join(pages).strip()
    if suffix == ".docx":
        doc = Document(str(path))
        chunks: list[str] = [p.text for p in doc.paragraphs if p.text.strip()]
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    chunks.append(row_text)
        return "\n".join(chunks).strip()
    if suffix in {".txt", ".md", ".rtf"}:
        return path.read_text(encoding="utf-8", errors="ignore").strip()

    raise ValueError(f"Unsupported resume format '{suffix}'. Use PDF, DOCX, or TXT.")


def _extract_skills_section(text: str) -> str:
    """Return text belonging to explicit Skills sections for higher weighting."""
    lines = text.splitlines()
    captured: list[str] = []
    in_skills = False
    for line in lines:
        stripped = line.strip()
        if _SKILL_SECTION_RE.match(stripped):
            in_skills = True
            continue
        if in_skills and _OTHER_SECTION_RE.match(stripped):
            in_skills = False
            continue
        if in_skills and stripped:
            captured.append(stripped)
        elif re.match(r"(?i)^(?:skills|tech\s*stack|technologies)\s*:", stripped):
            captured.append(stripped)
    return "\n".join(captured)


def extract_skills_from_text(text: str, extra_skills: Iterable[str] | None = None, max_skills: int = 25) -> list[str]:
    """Extract and rank desired key skills from resume text."""
    if not text or not text.strip():
        return []

    skills_section = _extract_skills_section(text)
    scored: list[tuple[float, str]] = []

    for skill, patterns in _COMPILED_PATTERNS.items():
        total_hits = sum(len(p.findall(text)) for p in patterns)
        if total_hits == 0:
            continue
        section_hits = sum(len(p.findall(skills_section)) for p in patterns) if skills_section else 0
        # Skills in dedicated skills section get strong priority, plus frequency
        weight = (section_hits * 3.0) + min(total_hits, 6)
        scored.append((weight, skill))

    if extra_skills:
        lowered = text.lower()
        for custom in extra_skills:
            clean = custom.strip()
            if clean and re.search(rf"\b{re.escape(clean.lower())}\b", lowered):
                if not any(s.lower() == clean.lower() for _, s in scored):
                    scored.append((4.0, clean))

    scored.sort(key=lambda item: (-item[0], item[1].lower()))
    return [skill for _, skill in scored[:max_skills]]


def extract_experience_hint(text: str) -> float | None:
    """Optionally detect years of experience mentioned in resume text."""
    matches = re.findall(r"(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)\s+(?:of\s+)?experience", text, re.IGNORECASE)
    if not matches:
        matches = re.findall(r"experience\s*[:\-]?\s*(\d{1,2}(?:\.\d)?)\s*\+?\s*(?:years?|yrs?)", text, re.IGNORECASE)
    if not matches:
        return None
    vals = [float(m) for m in matches if float(m) <= 45]
    return max(vals) if vals else None


def parse_resume(file_path: str | Path, extra_skills: Iterable[str] | None = None) -> dict:
    """Parse resume file and return extracted skills, experience hint, and snippet."""
    text = extract_text_from_resume(file_path)
    skills = extract_skills_from_text(text, extra_skills=extra_skills)
    exp_hint = extract_experience_hint(text)
    return {
        "text_length": len(text),
        "skills": skills,
        "experience_hint": exp_hint,
        "preview": text[:600],
    }

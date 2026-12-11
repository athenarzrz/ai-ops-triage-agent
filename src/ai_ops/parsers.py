import email
import email.policy
import io
import json
import re
from pathlib import Path

from pypdf import PdfReader

from ai_ops.models import IngestInput

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".pdf", ".eml", ".txt", ".md", ".json"})
HTML_TAG_RE = re.compile(r"<[^>]+>")


def _extract_pdf_text(data: bytes) -> str:
    try:
        reader = PdfReader(io.BytesIO(data))
        pages = [page.extract_text() or "" for page in reader.pages]
        text = "\n".join(p.strip() for p in pages if p.strip())
        return text or "[Empty or image-only PDF: no extractable text]"
    except Exception as exc:
        return f"[PDF parse warning: {exc}]"


def _extract_eml(data: bytes, filename: str) -> IngestInput:
    msg = email.message_from_bytes(data, policy=email.policy.default)
    sender = str(msg.get("From", "")).strip()
    subject = str(msg.get("Subject", "")).strip()

    body_text = ""
    if msg.is_multipart():
        html_fallback = ""
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            ctype = part.get_content_type()
            try:
                payload = part.get_content()
            except Exception:
                raw = part.get_payload(decode=True) or b""
                payload = raw.decode("utf-8", errors="replace")
            if ctype == "text/plain" and isinstance(payload, str):
                body_text += payload + "\n"
            elif ctype == "text/html" and isinstance(payload, str) and not html_fallback:
                html_fallback = HTML_TAG_RE.sub(" ", payload)
        content = body_text.strip() or " ".join(html_fallback.split())
    else:
        raw_content = msg.get_content()
        content = str(raw_content).strip() if raw_content else ""

    return IngestInput(
        source_type="email",
        filename=filename,
        sender=sender,
        subject=subject or filename,
        content=content or "[Empty email body]",
    )


def _extract_json(data: bytes, filename: str) -> IngestInput:
    raw = data.decode("utf-8", errors="replace")
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            sender = str(obj.get("sender") or obj.get("from") or "")
            subject = str(obj.get("subject") or obj.get("title") or filename)
            content = str(obj.get("content") or obj.get("body") or json.dumps(obj, indent=2))
            return IngestInput(
                source_type="upload",
                filename=filename,
                sender=sender,
                subject=subject,
                content=content,
            )
    except json.JSONDecodeError:
        pass
    return IngestInput(source_type="upload", filename=filename, subject=filename, content=raw)


def parse_file_bytes(filename: str, data: bytes) -> IngestInput:
    """Parse uploaded PDF, EML, JSON, or plain-text bytes into IngestInput."""
    ext = Path(filename).suffix.lower()
    if ext == ".pdf":
        return IngestInput(
            source_type="upload",
            filename=filename,
            subject=Path(filename).stem.replace("_", " "),
            content=_extract_pdf_text(data),
        )
    if ext == ".eml":
        return _extract_eml(data, filename)
    if ext == ".json":
        return _extract_json(data, filename)

    text = data.decode("utf-8", errors="replace").strip()
    first_line = text.splitlines()[0][:80] if text else filename
    return IngestInput(
        source_type="upload",
        filename=filename,
        subject=first_line or filename,
        content=text or "[Empty file]",
    )


def parse_path(path: Path) -> list[IngestInput]:
    """Parse a single file or all supported files in a directory (1 level)."""
    if path.is_file():
        return [parse_file_bytes(path.name, path.read_bytes())]
    if path.is_dir():
        inputs: list[IngestInput] = []
        for child in sorted(path.iterdir()):
            if child.is_file() and child.suffix.lower() in SUPPORTED_EXTENSIONS:
                item = parse_file_bytes(child.name, child.read_bytes())
                item.source_type = "cli"
                inputs.append(item)
        return inputs
    raise FileNotFoundError(f"Path not found: {path}")

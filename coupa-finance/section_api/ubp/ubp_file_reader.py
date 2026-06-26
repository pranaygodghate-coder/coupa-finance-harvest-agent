"""UBP reference data reader (copied for the section_api / big_query service).

Reads Coupa UBP/Compose reference PDFs from a fixed GCS folder:
  gs://{GCS_BUCKET_NAME}/qbr_data/ubp_data/

Same GCS-based, timestamp-driven cache strategy as the agent copy
(coupa-finance/agent/sub_agents/ubp_conversion/tools/ubp_file_reader.py). The
only adaptation for this service is credential resolution: it uses an explicit
service-account JSON only when GCS_SERVICE_ACCOUNT_FILE points at an existing
file, otherwise it relies on Application Default Credentials (which is how the
section_api Cloud Run service authenticates).

Public API:
  read_ubp_reference_data() -> str
"""

import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

# ── Optional imports ─────────────────────────────────────────────────────────
try:
    from google.cloud import storage
    GCS_AVAILABLE = True
except ImportError:
    GCS_AVAILABLE = False

try:
    from google.oauth2 import service_account
    SA_AVAILABLE = True
except ImportError:
    SA_AVAILABLE = False

try:
    import fitz  # PyMuPDF
    FITZ_AVAILABLE = True
except ImportError:
    FITZ_AVAILABLE = False

try:
    import PyPDF2
    PYPDF2_AVAILABLE = True
except ImportError:
    PYPDF2_AVAILABLE = False

try:
    import vertexai
    from vertexai.generative_models import GenerativeModel, Part
    VERTEXAI_AVAILABLE = True
except ImportError:
    VERTEXAI_AVAILABLE = False

# ── Constants ─────────────────────────────────────────────────────────────────
GCS_UBP_PREFIX = "qbr_data/ubp_data/"
GCS_CACHE_PREFIX = "qbr_data/ubp_data/.cache/"
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", 4))
MIN_TEXT_THRESHOLD = int(os.environ.get("MIN_TEXT_THRESHOLD", 500))
MAX_VISION_PAGES = int(os.environ.get("MAX_VISION_PAGES", 15))
VISION_MODEL = os.environ.get("VISION_MODEL", "gemini-2.5-flash")
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".json"}

# ── In-memory cache (per-process) ─────────────────────────────────────────────
_IN_MEMORY_CACHE: dict[str, str] = {}


def _project() -> str | None:
    return os.environ.get("GCP_PROJECT_ID") or os.environ.get("GOOGLE_PROJECT")


# ── GCS client ───────────────────────────────────────────────────────────────

def _get_gcs_client():
    """Create a GCS client, preferring explicit service-account JSON when present.

    Resolution order:
      1. GCS_SERVICE_ACCOUNT_FILE env var pointing at an existing JSON file.
      2. Application Default Credentials (Cloud Run / gcloud auth) — the default.
    """
    sa_path = os.environ.get("GCS_SERVICE_ACCOUNT_FILE", "")
    if sa_path and SA_AVAILABLE and os.path.exists(sa_path):
        creds = service_account.Credentials.from_service_account_file(
            sa_path,
            scopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
        return storage.Client(project=_project(), credentials=creds)
    return storage.Client(project=_project())


# ── GCS cache helpers (no local files) ────────────────────────────────────────

def _sanitize(filename: str) -> str:
    return filename.replace(" ", "_").replace("'", "").replace("\u2019", "")


def _cache_txt_key(filename: str) -> str:
    return GCS_CACHE_PREFIX + _sanitize(filename) + ".txt"


def _cache_meta_key(filename: str) -> str:
    return GCS_CACHE_PREFIX + _sanitize(filename) + ".meta"


def _gcs_read_blob_text(bucket, blob_name: str) -> str | None:
    try:
        blob = bucket.blob(blob_name)
        if not blob.exists():
            return None
        return blob.download_as_text(encoding="utf-8")
    except Exception:
        return None


def _gcs_write_blob_text(bucket, blob_name: str, content: str) -> None:
    try:
        bucket.blob(blob_name).upload_from_string(content, content_type="text/plain; charset=utf-8")
    except Exception as e:
        print(f"  [Cache write error] {blob_name}: {e}")


def _gcs_delete_cache(bucket, filename: str) -> None:
    for key in (_cache_txt_key(filename), _cache_meta_key(filename)):
        try:
            blob = bucket.blob(key)
            if blob.exists():
                blob.delete()
        except Exception:
            pass


def _check_gcs_cache(bucket, filename: str, gcs_updated: str) -> str | None:
    stored_ts = _gcs_read_blob_text(bucket, _cache_meta_key(filename))
    if stored_ts and stored_ts.strip() == gcs_updated:
        cached = _gcs_read_blob_text(bucket, _cache_txt_key(filename))
        if cached is not None:
            print(f"  [UBP GCS cache hit] {filename}")
            return cached
    return None


def _write_gcs_cache(bucket, filename: str, content: str, gcs_updated: str) -> None:
    _gcs_write_blob_text(bucket, _cache_txt_key(filename), content)
    _gcs_write_blob_text(bucket, _cache_meta_key(filename), gcs_updated)


# ── Vision / extraction helpers ───────────────────────────────────────────────

def _ensure_vertexai():
    try:
        project = _project() or ""
        location = os.environ.get("GCP_REGION")
        if project:
            vertexai.init(project=project, location=location)
    except Exception:
        pass


def _vision_extract(image_parts: list, label: str) -> str:
    _ensure_vertexai()
    model = GenerativeModel(VISION_MODEL)
    parts = []
    for img_bytes, mime in image_parts:
        parts.append(Part.from_data(img_bytes, mime_type=mime))
    parts.append(
        f"You are given {len(image_parts)} page(s) from a document. "
        "Extract ALL text, tables, metrics, and data. "
        "Output '--- Page N ---' before each page. "
        "Preserve table structure using | separators. "
        "Include every number, label, percentage, date, and KPI visible."
    )
    try:
        resp = model.generate_content(
            parts,
            generation_config={"temperature": 0.1, "max_output_tokens": 65536},
        )
        if resp.text:
            return f"[Vision API — {label}]\n{resp.text}"
    except Exception as e:
        print(f"  [Vision batch error for {label}: {e}]")
    return f"[Vision API could not extract content from {label}]"


def _read_pdf(filepath: str) -> str:
    text = ""
    try:
        if FITZ_AVAILABLE:
            doc = fitz.open(filepath)
            text = "\n".join(page.get_text() for page in doc)
            doc.close()
        elif PYPDF2_AVAILABLE:
            with open(filepath, "rb") as f:
                reader = PyPDF2.PdfReader(f)
                for page in reader.pages:
                    extracted = page.extract_text()
                    if extracted:
                        text += extracted + "\n"

        if len(text.strip()) >= MIN_TEXT_THRESHOLD:
            return text

        # Fall back to Vision API
        if FITZ_AVAILABLE and VERTEXAI_AVAILABLE:
            doc = fitz.open(filepath)
            image_parts = []
            for i in range(min(len(doc), MAX_VISION_PAGES)):
                pix = doc[i].get_pixmap(dpi=100)
                image_parts.append((pix.tobytes("png"), "image/png"))
            doc.close()
            return _vision_extract(image_parts, os.path.basename(filepath))
        return text or "[Could not extract PDF content]"
    except Exception as e:
        return f"[ERROR reading PDF: {e}]"


def _read_file(filepath: str) -> str:
    ext = os.path.splitext(filepath)[1].lower()
    if ext == ".pdf":
        return _read_pdf(filepath)
    if ext in (".txt", ".json"):
        try:
            with open(filepath, "r", encoding="utf-8") as f:
                return f.read()
        except UnicodeDecodeError:
            with open(filepath, "r", encoding="latin-1") as f:
                return f.read()
    return f"[Unsupported type: {ext}]"


# ── Main public tool ──────────────────────────────────────────────────────────

def read_ubp_reference_data() -> str:
    """Read Coupa UBP/Compose reference materials from GCS (qbr_data/ubp_data/).

    Returns:
        str: Concatenated extracted text from all UBP reference PDFs, or an error string.
    """
    if not GCS_AVAILABLE:
        return "ERROR: google-cloud-storage is not installed. Cannot read UBP reference data."

    if "ubp_reference" in _IN_MEMORY_CACHE:
        print("[UBP file reader] in-memory cache hit — skipping GCS re-read")
        return _IN_MEMORY_CACHE["ubp_reference"]

    bucket_name = os.environ.get("GCS_BUCKET_NAME", "coupa-dashboard-outputs")

    try:
        client = _get_gcs_client()
        bucket = client.bucket(bucket_name)

        blobs = [
            b for b in bucket.list_blobs(prefix=GCS_UBP_PREFIX)
            if not b.name.endswith("/")
            and not b.name.startswith(GCS_CACHE_PREFIX)
            and os.path.splitext(b.name)[1].lower() in SUPPORTED_EXTENSIONS
        ]

        if not blobs:
            return (
                f"ERROR: No files found under gs://{bucket_name}/{GCS_UBP_PREFIX}\n"
                "Upload UBP reference PDFs to that folder and try again."
            )

        def _process_blob(blob):
            filename = os.path.basename(blob.name)
            gcs_updated = blob.updated.isoformat() if blob.updated else "unknown"

            cached = _check_gcs_cache(bucket, filename, gcs_updated)
            if cached is not None:
                return filename, cached

            print(f"  [UBP extracting] {filename} (GCS updated: {gcs_updated})")
            _gcs_delete_cache(bucket, filename)

            ext = os.path.splitext(filename)[1].lower()
            tmp = tempfile.NamedTemporaryFile(suffix=ext, delete=False)
            tmp_path = tmp.name
            tmp.close()
            try:
                blob.download_to_filename(tmp_path)
                content = _read_file(tmp_path)
            finally:
                for _ in range(3):
                    try:
                        os.unlink(tmp_path)
                        break
                    except PermissionError:
                        time.sleep(0.2)

            _write_gcs_cache(bucket, filename, content, gcs_updated)
            return filename, content

        results: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            future_map = {executor.submit(_process_blob, blob): blob for blob in blobs}
            for future in as_completed(future_map):
                fname, content = future.result()
                results[fname] = content

        all_parts = []
        for blob in blobs:
            filename = os.path.basename(blob.name)
            all_parts.append(f"\n{'='*60}")
            all_parts.append(f"FILE: {filename}")
            all_parts.append(f"{'='*60}\n")
            all_parts.append(results.get(filename, "[No content]"))

        header = (
            f"{'='*60}\n"
            f"UBP REFERENCE DATA — {len(blobs)} file(s) from "
            f"gs://{bucket_name}/{GCS_UBP_PREFIX}\n"
            f"{'='*60}\n"
        )
        output = header + "".join(all_parts)
        _IN_MEMORY_CACHE["ubp_reference"] = output
        return output

    except Exception as e:
        return f"ERROR: Failed to read UBP reference data from GCS: {e}"

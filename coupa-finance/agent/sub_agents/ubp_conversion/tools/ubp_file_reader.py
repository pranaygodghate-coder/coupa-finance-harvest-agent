"""UBP reference data reader.

Reads Coupa UBP/Compose reference PDFs from a fixed GCS folder:
  gs://{UBP_GCS_BUCKET}/ubp_data/

Cache strategy (GCS-based, timestamp-driven):
  Cache lives entirely in GCS under:
    ubp_data/.cache/{sanitized_name}.txt   ← extracted text
    ubp_data/.cache/{sanitized_name}.meta  ← GCS blob `updated` timestamp

  On every read, each source blob's `updated` timestamp is compared to its .meta:
    • Match          → download .txt from GCS cache (no Vision/PDF extraction)
    • Mismatch/miss  → re-extract file, upload new .txt + .meta to GCS cache
  This handles:
    • New file uploaded to the folder  → no .meta exists  → extract + cache
    • Same filename re-uploaded        → GCS `updated` changes → invalidate + re-extract
    • Unchanged file                   → timestamps match → fast GCS cache hit

  No local files are ever written — safe for Cloud Run ephemeral containers.

Public API:
  read_ubp_reference_data() -> str
    Called by the UBP conversion agent to get the full UBP methodology content.
"""

import os
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from google.oauth2 import service_account

# ── Optional imports ─────────────────────────────────────────────────────────
try:
    from google.cloud import storage
    GCS_AVAILABLE = True
except ImportError:
    GCS_AVAILABLE = False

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

# ── Constants ────────────────────────────────────────────────────
# UBP reference data lives in its OWN bucket/folder, separate from the shared
# GCS_BUCKET_NAME the account file readers use. Override via UBP_GCS_BUCKET.
UBP_GCS_BUCKET = os.environ.get("UBP_GCS_BUCKET", "coupa-harvest-finance-v2-new")
GCS_UBP_PREFIX = "ubp_data/"
GCS_CACHE_PREFIX = "ubp_data/.cache/"
MAX_WORKERS = int(os.environ.get("MAX_WORKERS", 4))
MIN_TEXT_THRESHOLD = int(os.environ.get("MIN_TEXT_THRESHOLD", 500))
MAX_VISION_PAGES = int(os.environ.get("MAX_VISION_PAGES", 15))
VISION_MODEL = os.environ.get("VISION_MODEL", "gemini-2.5-flash")
SUPPORTED_EXTENSIONS = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".json"}

# ── In-memory cache (per-process) ─────────────────────────────────────────────
# Prevents the LLM from triggering duplicate GCS reads if it calls the tool twice.
_IN_MEMORY_CACHE: dict[str, str] = {}


# ── GCS client ───────────────────────────────────────────────────────────────

def _get_gcs_client():
    """Create a GCS client, preferring explicit service-account JSON when present."""
    # tools/ -> ubp_conversion/ -> sub_agents/ -> agent/  (3 levels up)
    agent_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sa_path = os.environ.get(
        "GCS_SERVICE_ACCOUNT_FILE",
        os.path.join(agent_dir, "pro-dev-aicoe-harvest-001b3c400d70.json"),
    )
    if os.path.exists(sa_path):
        creds = service_account.Credentials.from_service_account_file(
            sa_path,
            scopes=["https://www.googleapis.com/auth/cloud-platform"],
        )
        return storage.Client(
            project=os.environ.get("GOOGLE_CLOUD_PROJECT"),
            credentials=creds,
        )
    return storage.Client()


# ── GCS cache helpers (no local files) ────────────────────────────────────────

def _sanitize(filename: str) -> str:
    return filename.replace(" ", "_").replace("'", "").replace("\u2019", "")


def _cache_txt_key(filename: str) -> str:
    return GCS_CACHE_PREFIX + _sanitize(filename) + ".txt"


def _cache_meta_key(filename: str) -> str:
    return GCS_CACHE_PREFIX + _sanitize(filename) + ".meta"


def _gcs_read_blob_text(bucket, blob_name: str) -> str | None:
    """Download a GCS blob as a UTF-8 string. Returns None if not found."""
    try:
        blob = bucket.blob(blob_name)
        if not blob.exists():
            return None
        return blob.download_as_text(encoding="utf-8")
    except Exception:
        return None


def _gcs_write_blob_text(bucket, blob_name: str, content: str) -> None:
    """Upload a string as a UTF-8 GCS blob."""
    try:
        bucket.blob(blob_name).upload_from_string(content, content_type="text/plain; charset=utf-8")
    except Exception as e:
        print(f"  [Cache write error] {blob_name}: {e}")


def _gcs_delete_cache(bucket, filename: str) -> None:
    """Delete .txt and .meta cache blobs for a file (forces re-extraction)."""
    for key in (_cache_txt_key(filename), _cache_meta_key(filename)):
        try:
            blob = bucket.blob(key)
            if blob.exists():
                blob.delete()
        except Exception:
            pass


def _check_gcs_cache(bucket, filename: str, gcs_updated: str) -> str | None:
    """Return cached text if the stored timestamp matches gcs_updated, else None."""
    stored_ts = _gcs_read_blob_text(bucket, _cache_meta_key(filename))
    if stored_ts and stored_ts.strip() == gcs_updated:
        cached = _gcs_read_blob_text(bucket, _cache_txt_key(filename))
        if cached is not None:
            print(f"  [UBP GCS cache hit] {filename}")
            return cached
    return None


def _write_gcs_cache(bucket, filename: str, content: str, gcs_updated: str) -> None:
    """Upload extracted text + timestamp to GCS cache."""
    _gcs_write_blob_text(bucket, _cache_txt_key(filename), content)
    _gcs_write_blob_text(bucket, _cache_meta_key(filename), gcs_updated)


# ── Vision / extraction helpers ───────────────────────────────────────────────

def _ensure_vertexai():
    try:
        project = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
        location = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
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
    """Read Coupa UBP/Compose reference materials from GCS (ubp_data/).

    These are the shared Coupa methodology documents (pricing strategy, FastTrack
    program overview, sales enablement) used to generate UBP conversion analyses.

    Cache strategy: GCS-based, timestamp-driven — no local files written.
      Cache lives in GCS at: ubp_data/.cache/
      • Each file gets a .txt (extracted text) and .meta (GCS updated timestamp).
      • On every call, the source blob's `updated` timestamp is compared to .meta.
      • New file        → no .meta → extract and cache in GCS.
      • Re-uploaded file → `updated` changes → delete old cache, re-extract, re-cache.
      • Unchanged file  → timestamps match → read .txt directly from GCS cache.

    Returns:
        str: Concatenated extracted text from all UBP reference PDFs, or an error string.
    """
    if not GCS_AVAILABLE:
        return "ERROR: google-cloud-storage is not installed. Cannot read UBP reference data."

    bucket_name = UBP_GCS_BUCKET

    try:
        client = _get_gcs_client()
        bucket = client.bucket(bucket_name)

        # List source blobs (exclude .cache/ prefix blobs)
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

        # Folder signature = sorted (name, updated) for every source blob.
        # Cheap (metadata only) and changes whenever a file is added, updated,
        # or deleted. Reuse the in-memory result only while this is unchanged.
        signature = "|".join(
            f"{x.name}:{x.updated.isoformat() if x.updated else 'unknown'}"
            for x in sorted(blobs, key=lambda x: x.name)
        )
        if (
            _IN_MEMORY_CACHE.get("ubp_signature") == signature
            and "ubp_reference" in _IN_MEMORY_CACHE
        ):
            print("[UBP file reader] in-memory cache hit (folder unchanged) — skipping re-read")
            return _IN_MEMORY_CACHE["ubp_reference"]

        def _process_blob(blob):
            filename = os.path.basename(blob.name)
            gcs_updated = blob.updated.isoformat() if blob.updated else "unknown"

            # Check GCS cache
            cached = _check_gcs_cache(bucket, filename, gcs_updated)
            if cached is not None:
                return filename, cached

            # Cache miss or stale — re-extract from source blob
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

            # Write cache back to GCS
            _write_gcs_cache(bucket, filename, content, gcs_updated)
            return filename, content

        # Process in parallel
        results: dict[str, str] = {}
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            future_map = {executor.submit(_process_blob, blob): blob for blob in blobs}
            for future in as_completed(future_map):
                fname, content = future.result()
                results[fname] = content

        # Build output in stable order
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
        _IN_MEMORY_CACHE["ubp_signature"] = signature
        return output

    except Exception as e:
        return f"ERROR: Failed to read UBP reference data from GCS: {e}"

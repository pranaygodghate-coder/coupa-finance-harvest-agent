import os
import io
import tempfile
import zipfile
import hashlib
from concurrent.futures import ThreadPoolExecutor, as_completed
import PyPDF2

# Try to import GCS client
try:
    from google.cloud import storage
    GCS_AVAILABLE = True
except ImportError:
    GCS_AVAILABLE = False

# Optional imports with fallbacks
try:
    from docx import Document as DocxDocument
    DOCX_AVAILABLE = True
except ImportError:
    DOCX_AVAILABLE = False

try:
    from openpyxl import load_workbook
    XLSX_AVAILABLE = True
except ImportError:
    XLSX_AVAILABLE = False

try:
    from pptx import Presentation
    PPTX_AVAILABLE = True
except ImportError:
    PPTX_AVAILABLE = False

try:
    import fitz  # PyMuPDF
    FITZ_AVAILABLE = True
except ImportError:
    FITZ_AVAILABLE = False

try:
    import vertexai
    from vertexai.generative_models import GenerativeModel, Part
    VERTEXAI_AVAILABLE = True
except ImportError:
    VERTEXAI_AVAILABLE = False

# Minimum chars threshold — below this, fall back to Vision API
MIN_TEXT_THRESHOLD = 500
# Max pages/images to send to Vision API
MAX_VISION_PAGES = 10
# Vision model (2.0-flash is 3-4x faster than 2.5-flash for extraction)
VISION_MODEL = "gemini-2.5-flash"

# Parallel processing
MAX_WORKERS = 6
# Cache directory name (created inside each account data folder)
CACHE_DIR_NAME = ".extraction_cache"
# Name of the combined extraction cache file stored in the GCS account folder.
# Lives next to the data files at account_details/<account>/<this name>.
GCS_EXTRACTED_CACHE_NAME = "_extracted_cache.txt"

# Generic Coupa reference files — same content for every customer.
# Skipped to reduce token count (~73K chars saved per account).
GENERIC_SKIP_PATTERNS = [
    "UBP_Sales_Enablement",
    "UBP+Compose_Pricing",
    "Compose_FastTrack",
    "CLT_-_UBP",
]


def _is_generic_file(filename: str) -> bool:
    """Return True if filename matches a known generic Coupa reference deck."""
    name_lower = filename.lower().replace(" ", "_")
    return any(pat.lower() in name_lower for pat in GENERIC_SKIP_PATTERNS)


def _ensure_vertexai():
    """Ensure Vertex AI is initialized for Vision API calls."""
    try:
        project = os.environ.get("GOOGLE_CLOUD_PROJECT", os.environ.get("GCP_PROJECT_ID", ""))
        location = os.environ.get("GOOGLE_CLOUD_LOCATION", os.environ.get("GCP_REGION", "us-central1"))
        if project:
            vertexai.init(project=project, location=location)
    except Exception:
        pass


# ── Caching helpers ──────────────────────────────────────────────────────────

def _sanitize_cache_name(filename: str) -> str:
    """Create a safe cache filename."""
    return filename.replace(" ", "_").replace("\u2019", "").replace("'", "")


def _get_local_cache_dir(source_dir: str) -> str:
    """Get/create cache directory inside a source directory."""
    cache_dir = os.path.join(source_dir, CACHE_DIR_NAME)
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def _get_gcs_cache_dir(account_name: str) -> str:
    """Get/create cache directory for GCS account data."""
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cache_dir = os.path.join(base_dir, "data", CACHE_DIR_NAME, account_name)
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def _check_local_cache(filepath: str, cache_dir: str):
    """Return cached text if cache file exists and is newer than source."""
    filename = os.path.basename(filepath)
    cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
    if not os.path.exists(cache_path):
        return None
    if os.path.getmtime(cache_path) >= os.path.getmtime(filepath):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                print(f"  [Cache hit] {filename}")
                return f.read()
        except Exception:
            pass
    return None


def _check_gcs_cache(filename: str, cache_dir: str):
    """Return cached text for a GCS blob if available."""
    cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
    if os.path.exists(cache_path):
        try:
            with open(cache_path, "r", encoding="utf-8") as f:
                print(f"  [Cache hit] {filename}")
                return f.read()
        except Exception:
            pass
    return None


def _save_to_cache(cache_dir: str, filename: str, content: str):
    """Save extracted text to cache file."""
    try:
        cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
        with open(cache_path, "w", encoding="utf-8") as f:
            f.write(content)
    except Exception:
        pass


# ── Vision & file readers ────────────────────────────────────────────────────

def _vision_extract_from_images(image_parts: list, source_label: str) -> str:
    """Send all images to Gemini Vision in a single batched API call."""
    _ensure_vertexai()
    model = GenerativeModel(VISION_MODEL)

    # Build multi-image content for a single API call
    content_parts = []
    for img_bytes, mime_type in image_parts:
        content_parts.append(Part.from_data(img_bytes, mime_type=mime_type))

    content_parts.append(
        f"You are given {len(image_parts)} page/image(s) from a document. "
        "Extract ALL text, numbers, tables, metrics, and data from every page. "
        "Output a '--- Page N ---' header before each page's content. "
        "Preserve table structure using | column separators and newlines for rows. "
        "Include every number, label, percentage, date, and KPI visible."
    )

    try:
        response = model.generate_content(
            content_parts,
            generation_config={"temperature": 0.1, "max_output_tokens": 65536},
        )
        if response.text:
            return f"[Extracted via Vision API from {source_label}]\n{response.text}"
    except Exception as e:
        # Batch call failed — fall back to sequential per-page extraction
        print(f"  [Vision batch failed for {source_label}: {e}] Trying sequential...")
        all_text = []
        for i, (img_bytes, mime_type) in enumerate(image_parts):
            try:
                image_part = Part.from_data(img_bytes, mime_type=mime_type)
                resp = model.generate_content(
                    [
                        image_part,
                        "Extract ALL text, numbers, tables, metrics, and data from this image. "
                        "Preserve table structure using | column separators and newlines for rows. "
                        "Include every number, label, percentage, date, and KPI visible."
                    ],
                    generation_config={"temperature": 0.1, "max_output_tokens": 8192},
                )
                if resp.text:
                    all_text.append(f"\n--- Page/Image {i+1} ---\n{resp.text}")
            except Exception as page_e:
                all_text.append(f"\n--- Page/Image {i+1} ---\n[Vision error: {str(page_e)}]")
        if all_text:
            return f"[Extracted via Vision API from {source_label}]\n" + "\n".join(all_text)

    return f"[Vision API could not extract content from {source_label}]"


def _read_pdf_with_vision(filepath: str) -> str:
    """Fallback: render PDF pages as images via PyMuPDF, send to Gemini Vision."""
    if not FITZ_AVAILABLE or not VERTEXAI_AVAILABLE:
        return "[Vision fallback unavailable — install pymupdf and google-cloud-aiplatform]"
    try:
        doc = fitz.open(filepath)
        image_parts = []
        for page_num in range(min(len(doc), MAX_VISION_PAGES)):
            page = doc[page_num]
            pix = page.get_pixmap(dpi=100)
            img_bytes = pix.tobytes("png")
            image_parts.append((img_bytes, "image/png"))
        doc.close()
        return _vision_extract_from_images(image_parts, os.path.basename(filepath))
    except Exception as e:
        return f"[Vision PDF fallback failed: {str(e)}]"


def _read_docx_with_vision(filepath: str) -> str:
    """Fallback: extract embedded images from DOCX, send to Gemini Vision."""
    if not VERTEXAI_AVAILABLE:
        return "[Vision fallback unavailable — install google-cloud-aiplatform]"
    try:
        image_parts = []
        with zipfile.ZipFile(filepath) as z:
            image_files = sorted([
                f for f in z.namelist()
                if f.startswith('word/media/')
                and f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.tiff', '.emf'))
            ])
            for img_file in image_files[:MAX_VISION_PAGES]:
                img_bytes = z.read(img_file)
                ext = img_file.rsplit('.', 1)[-1].lower()
                mime_map = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png',
                            'gif': 'image/gif', 'bmp': 'image/bmp', 'tiff': 'image/tiff', 'emf': 'image/emf'}
                mime = mime_map.get(ext, f'image/{ext}')
                image_parts.append((img_bytes, mime))

        if not image_parts:
            return "[No embedded images found in DOCX]"
        return _vision_extract_from_images(image_parts, os.path.basename(filepath))
    except Exception as e:
        return f"[DOCX Vision fallback failed: {str(e)}]"


def _read_pdf(filepath: str) -> str:
    """Extract text from PDF file. Uses fitz (PyMuPDF) for speed, falls back to PyPDF2, then Vision API."""
    text = ""
    try:
        if FITZ_AVAILABLE:
            doc = fitz.open(filepath)
            parts = []
            for page in doc:
                parts.append(page.get_text())
            doc.close()
            text = "\n".join(parts)
        else:
            with open(filepath, "rb") as f:
                reader = PyPDF2.PdfReader(f)
                for page in reader.pages:
                    extracted = page.extract_text()
                    if extracted:
                        text += extracted + "\n"

        if len(text.strip()) >= MIN_TEXT_THRESHOLD:
            return text

        # Text extraction yielded very little — try Vision API fallback
        print(f"  [Vision fallback] PDF text too short ({len(text.strip())} chars), using Vision API for {os.path.basename(filepath)}")
        vision_result = _read_pdf_with_vision(filepath)
        if vision_result and not vision_result.startswith("[Vision"):
            return vision_result
        # If vision also failed, return whatever we have
        return vision_result if len(text.strip()) == 0 else text
    except Exception as e:
        return f"[ERROR reading PDF: {str(e)}]"


def _read_docx(filepath: str) -> str:
    """Extract text from Word document. Falls back to Vision API for image-heavy docs."""
    if not DOCX_AVAILABLE:
        return "[python-docx not installed - cannot read .docx files]"
    try:
        doc = DocxDocument(filepath)
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]

        # Also extract text from tables
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    paragraphs.append(row_text)

        text = "\n".join(paragraphs) if paragraphs else ""

        if len(text.strip()) >= MIN_TEXT_THRESHOLD:
            return text

        # Text extraction yielded very little — try Vision API on embedded images
        print(f"  [Vision fallback] DOCX text too short ({len(text.strip())} chars), using Vision API for {os.path.basename(filepath)}")
        vision_result = _read_docx_with_vision(filepath)
        if vision_result and not vision_result.startswith("[Vision") and not vision_result.startswith("[No embedded"):
            return vision_result
        return vision_result if len(text.strip()) == 0 else text
    except Exception as e:
        return f"[ERROR reading DOCX: {str(e)}]"


def _read_xlsx(filepath: str) -> str:
    """Extract text from Excel spreadsheet."""
    if not XLSX_AVAILABLE:
        return "[openpyxl not installed - cannot read .xlsx files]"
    try:
        wb = load_workbook(filepath, data_only=True)
        all_text = []

        for sheet_name in wb.sheetnames:
            sheet = wb[sheet_name]
            all_text.append(f"\n=== Sheet: {sheet_name} ===")

            for row in sheet.iter_rows(values_only=True):
                # Filter out None values and convert to strings
                row_values = [str(cell) if cell is not None else "" for cell in row]
                if any(v.strip() for v in row_values):
                    all_text.append(" | ".join(row_values))

        return "\n".join(all_text) if all_text else "[Spreadsheet was empty]"
    except Exception as e:
        return f"[ERROR reading XLSX: {str(e)}]"


def _read_pptx(filepath: str) -> str:
    """Extract text from PowerPoint presentation."""
    if not PPTX_AVAILABLE:
        return "[python-pptx not installed - cannot read .pptx files]"
    try:
        prs = Presentation(filepath)
        all_text = []

        for slide_num, slide in enumerate(prs.slides, 1):
            slide_text = [f"\n=== Slide {slide_num} ==="]

            for shape in slide.shapes:
                if shape.has_text_frame:
                    for paragraph in shape.text_frame.paragraphs:
                        text = paragraph.text.strip()
                        if text:
                            slide_text.append(text)

                # Extract from tables in slides
                if shape.has_table:
                    for row in shape.table.rows:
                        row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                        if row_text:
                            slide_text.append(row_text)

            if len(slide_text) > 1:  # More than just the header
                all_text.extend(slide_text)

        return "\n".join(all_text) if all_text else "[Presentation was empty]"
    except Exception as e:
        return f"[ERROR reading PPTX: {str(e)}]"


def _read_txt(filepath: str) -> str:
    """Read plain text file."""
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            return f.read()
    except UnicodeDecodeError:
        # Try with different encoding
        try:
            with open(filepath, "r", encoding="latin-1") as f:
                return f.read()
        except Exception as e:
            return f"[ERROR reading TXT: {str(e)}]"
    except Exception as e:
        return f"[ERROR reading TXT: {str(e)}]"


def _read_single_file(filepath: str) -> str:
    """Dispatch to the correct reader based on file extension."""
    ext = os.path.splitext(filepath)[1].lower()
    if ext == ".pdf":
        return _read_pdf(filepath)
    elif ext == ".docx":
        return _read_docx(filepath)
    elif ext == ".xlsx":
        return _read_xlsx(filepath)
    elif ext == ".pptx":
        return _read_pptx(filepath)
    elif ext in (".txt", ".json"):
        return _read_txt(filepath)
    return f"[Unsupported file type: {ext}]"


def _process_files_in_dir(directory: str, source_label: str) -> str:
    """Read all supported files using parallel processing and caching."""
    supported_extensions = {'.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.json'}
    cache_dir = _get_local_cache_dir(directory)

    # Collect files to process
    files_to_process = []
    for filename in sorted(os.listdir(directory)):
        filepath = os.path.join(directory, filename)
        if os.path.isdir(filepath) or filename.startswith('.'):
            continue
        ext = os.path.splitext(filename)[1].lower()
        if ext not in supported_extensions:
            continue
        files_to_process.append((filename, filepath))

    if not files_to_process:
        return None

    def _process_one(item):
        filename, filepath = item
        cached = _check_local_cache(filepath, cache_dir)
        if cached is not None:
            return cached
        content = _read_single_file(filepath)
        _save_to_cache(cache_dir, filename, content)
        return content

    # Process files in parallel
    results = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_to_file = {
            executor.submit(_process_one, item): item[0]
            for item in files_to_process
        }
        for future in as_completed(future_to_file):
            filename = future_to_file[future]
            try:
                results[filename] = future.result()
            except Exception as e:
                results[filename] = f"[ERROR: {str(e)}]"

    # Build output in original sorted order
    all_content = []
    skipped = 0
    for filename, filepath in files_to_process:
        if _is_generic_file(filename):
            all_content.append(f"\n--- FILE: {filename} — [Skipped: generic Coupa reference material] ---")
            skipped += 1
            continue
        all_content.append(f"\n{'='*60}")
        all_content.append(f"FILE: {filename} ({source_label})")
        all_content.append(f"{'='*60}\n")
        all_content.append(results.get(filename, "[No content]"))

    summary = f"\n{'='*60}\nSUMMARY: Processed {len(files_to_process)} file(s) from {source_label} ({skipped} generic skipped)\n{'='*60}\n"
    return summary + "".join(all_content)


def list_available_accounts() -> str:
    """
    Lists all available customer accounts that have data files uploaded.

    Reads exclusively from the GCS bucket under account_details/.
    Each subfolder name represents an account (e.g., 'caseys', 'amazon').

    Returns:
        str: A list of available account folder names, or an error message.
    """
    if not GCS_AVAILABLE:
        return "ERROR: GCS client is not available. Install google-cloud-storage to read account data."

    accounts = []
    bucket_name = os.environ.get("GCS_BUCKET_NAME", "coupa-harvest-finance-v2-new")
    try:
        client = storage.Client()
        bucket = client.bucket(bucket_name)
        # List "subdirectories" under account_details/
        blobs = bucket.list_blobs(prefix="account_details/", delimiter="/")
        # Consume the iterator to populate prefixes
        _ = list(blobs)
        for prefix in blobs.prefixes:
            folder = prefix.replace("account_details/", "").strip("/")
            if folder:
                accounts.append(folder)
    except Exception as e:
        return f"ERROR: Could not list accounts from GCS gs://{bucket_name}/account_details/: {str(e)}"

    if not accounts:
        return f"No accounts found in gs://{bucket_name}/account_details/. Create a subfolder per account and upload the data files inside it."

    account_list = "\n".join(f"  - {a}" for a in sorted(accounts))
    return f"Available accounts (GCS gs://{bucket_name}/account_details/):\n{account_list}\n\nUse read_account_data with one of these account names."


def read_account_data(account_name: str) -> str:
    """
    Reads all supported files for a specific customer account.

    Reads exclusively from the GCS bucket at account_details/{account_name}/.

    Args:
        account_name: The account folder name (e.g., 'caseys', 'amazon').

    Returns:
        str: Concatenated content from all files for that account.
    """
    if not GCS_AVAILABLE:
        return "ERROR: GCS client is not available. Install google-cloud-storage to read account data."

    result = _read_account_from_gcs(account_name)
    if not result:
        return f"ERROR: Account '{account_name}' not found or has no supported files in GCS. Call list_available_accounts to see valid account names."
    return result


def _read_account_from_gcs(account_name: str) -> str:
    """Read all files for an account from GCS, backed by a GCS-stored extraction cache.

    Caching logic (cache lives in the same account folder in GCS):
      1. If the extraction cache (GCS_EXTRACTED_CACHE_NAME) exists AND is newer
         than every data file in the folder -> download and return it directly.
      2. If any data file is newer than the cache, OR the cache is missing ->
         re-extract all data files, upload the combined result back to GCS as
         the cache, and return it.
    """
    if not GCS_AVAILABLE:
        return None

    bucket_name = os.environ.get("GCS_BUCKET_NAME", "coupa-harvest-finance-v2-new")
    prefix = f"account_details/{account_name}/"
    cache_blob_name = f"{prefix}{GCS_EXTRACTED_CACHE_NAME}"
    print(f"[read_account_data] account='{account_name}' source=gs://{bucket_name}/{prefix}")

    try:
        client = storage.Client()
        bucket = client.bucket(bucket_name)
        blobs = list(bucket.list_blobs(prefix=prefix))
        print(f"[read_account_data] STEP 1 — listed {len(blobs)} blob(s) under {prefix}")

        if not blobs:
            print(f"[read_account_data] STEP 1 — no blobs found; nothing to read")
            return None

        supported_extensions = {'.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.json'}

        # Separate the extraction cache blob from the actual data blobs.
        cache_blob = None
        data_blobs = []  # list of (blob, filename, ext)
        for blob in blobs:
            if blob.name.endswith('/'):
                continue
            # The extraction cache itself is never treated as a data file.
            if blob.name == cache_blob_name:
                cache_blob = blob
                continue
            filename = os.path.basename(blob.name)
            ext = os.path.splitext(filename)[1].lower()
            if ext not in supported_extensions:
                continue
            data_blobs.append((blob, filename, ext))

        print(
            f"[read_account_data] STEP 2 — {len(data_blobs)} data file(s); "
            f"extraction cache {'PRESENT' if cache_blob is not None else 'ABSENT'}"
        )

        if not data_blobs:
            print(f"[read_account_data] STEP 2 — no supported data files; nothing to read")
            return None

        # ── STEP 3. Try the existing GCS cache, validated by timestamp ─────────
        if cache_blob is not None:
            cache_time = cache_blob.updated
            data_times = [b.updated for b, _, _ in data_blobs if b.updated is not None]
            newest_data_time = max(data_times) if data_times else None
            print(
                f"[read_account_data] STEP 3 — cache updated={cache_time}; "
                f"newest data file updated={newest_data_time}"
            )
            if (
                cache_time is not None
                and newest_data_time is not None
                and cache_time >= newest_data_time
            ):
                try:
                    cached_text = cache_blob.download_as_text()
                    print(
                        f"[read_account_data] STEP 3 — CACHE HIT: cache is newer than all "
                        f"{len(data_blobs)} data file(s) — returning cached extraction "
                        f"({len(cached_text)} chars)"
                    )
                    return cached_text
                except Exception as e:
                    print(f"[read_account_data] STEP 3 — cache read FAILED ({e}); re-extracting...")
            else:
                print(
                    f"[read_account_data] STEP 3 — CACHE STALE: a data file is newer than "
                    f"{GCS_EXTRACTED_CACHE_NAME} — re-extracting..."
                )
        else:
            print(f"[read_account_data] STEP 3 — no cache file present — extracting fresh...")

        # ── STEP 4. (Re)build the extraction from all data files ───────────────
        print(f"[read_account_data] STEP 4 — extracting {len(data_blobs)} file(s) in parallel (max_workers={MAX_WORKERS})...")
        def _process_blob(item):
            blob, filename, ext = item
            with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
                tmp_name = tmp.name
            try:
                blob.download_to_filename(tmp_name)
                return _read_single_file(tmp_name)
            finally:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass

        results = {}
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            future_map = {
                executor.submit(_process_blob, item): item[1]
                for item in data_blobs
            }
            for future in as_completed(future_map):
                fname = future_map[future]
                try:
                    results[fname] = future.result()
                except Exception as e:
                    results[fname] = f"[ERROR: {str(e)}]"
        print(f"[read_account_data] STEP 4 — extraction complete for {len(results)} file(s)")

        # Build output in order
        all_content = []
        skipped = 0
        for blob, filename, ext in data_blobs:
            if _is_generic_file(filename):
                all_content.append(f"\n--- FILE: {filename} — [Skipped: generic Coupa reference material] ---")
                skipped += 1
                continue
            all_content.append(f"\n{'='*60}")
            all_content.append(f"FILE: {filename} (from GCS)")
            all_content.append(f"{'='*60}\n")
            all_content.append(results.get(filename, "[No content]"))

        summary = f"\n{'='*60}\nSUMMARY: Processed {len(data_blobs)} file(s) from GCS gs://{bucket_name}/{prefix} ({skipped} generic skipped)\n{'='*60}\n"
        combined = summary + "".join(all_content)

        # ── STEP 5. Save the combined extraction back to GCS for next time ─────
        try:
            bucket.blob(cache_blob_name).upload_from_string(
                combined, content_type="text/plain; charset=utf-8"
            )
            print(f"[read_account_data] STEP 5 — cache written → gs://{bucket_name}/{cache_blob_name} ({len(combined)} chars)")
        except Exception as e:
            print(f"[read_account_data] STEP 5 — cache write FAILED ({e}); returning extracted content without caching")

        print(f"[read_account_data] STEP 6 — returning {len(combined)} chars to agent")
        return combined

    except Exception as e:
        print(f"[read_account_data] ERROR for account '{account_name}': {str(e)}")
        return None


# import os
# import io
# import tempfile
# import zipfile
# import hashlib
# from concurrent.futures import ThreadPoolExecutor, as_completed
# import PyPDF2

# # Try to import GCS client
# try:
#     from google.cloud import storage
#     GCS_AVAILABLE = True
# except ImportError:
#     GCS_AVAILABLE = False

# # Optional imports with fallbacks
# try:
#     from docx import Document as DocxDocument
#     DOCX_AVAILABLE = True
# except ImportError:
#     DOCX_AVAILABLE = False

# try:
#     from openpyxl import load_workbook
#     XLSX_AVAILABLE = True
# except ImportError:
#     XLSX_AVAILABLE = False

# try:
#     from pptx import Presentation
#     PPTX_AVAILABLE = True
# except ImportError:
#     PPTX_AVAILABLE = False

# try:
#     import fitz  # PyMuPDF
#     FITZ_AVAILABLE = True
# except ImportError:
#     FITZ_AVAILABLE = False

# try:
#     import vertexai
#     from vertexai.generative_models import GenerativeModel, Part
#     VERTEXAI_AVAILABLE = True
# except ImportError:
#     VERTEXAI_AVAILABLE = False

# # Minimum chars threshold — below this, fall back to Vision API
# MIN_TEXT_THRESHOLD = 500
# # Max pages/images to send to Vision API
# MAX_VISION_PAGES = 10
# # Vision model (2.0-flash is 3-4x faster than 2.5-flash for extraction)
# VISION_MODEL = "gemini-2.5-flash"

# # Parallel processing
# MAX_WORKERS = 6
# # Cache directory name (created inside each account data folder)
# CACHE_DIR_NAME = ".extraction_cache"
# # Name of the combined extraction cache file stored in the GCS account folder.
# # Lives next to the data files at account_details/<account>/<this name>.
# GCS_EXTRACTED_CACHE_NAME = "_extracted_cache.txt"

# # Generic Coupa reference files — same content for every customer.
# # Skipped to reduce token count (~73K chars saved per account).
# GENERIC_SKIP_PATTERNS = [
#     "UBP_Sales_Enablement",
#     "UBP+Compose_Pricing",
#     "Compose_FastTrack",
#     "CLT_-_UBP",
# ]


# def _is_generic_file(filename: str) -> bool:
#     """Return True if filename matches a known generic Coupa reference deck."""
#     name_lower = filename.lower().replace(" ", "_")
#     return any(pat.lower() in name_lower for pat in GENERIC_SKIP_PATTERNS)


# def _ensure_vertexai():
#     """Ensure Vertex AI is initialized for Vision API calls."""
#     try:
#         project = os.environ.get("GOOGLE_CLOUD_PROJECT", os.environ.get("PROJECT_ID", ""))
#         location = os.environ.get("GOOGLE_CLOUD_LOCATION", os.environ.get("CLOUD_ML_REGION", "us-central1"))
#         if project:
#             vertexai.init(project=project, location=location)
#     except Exception:
#         pass


# # ── Caching helpers ──────────────────────────────────────────────────────────

# def _sanitize_cache_name(filename: str) -> str:
#     """Create a safe cache filename."""
#     return filename.replace(" ", "_").replace("\u2019", "").replace("'", "")


# def _get_local_cache_dir(source_dir: str) -> str:
#     """Get/create cache directory inside a source directory."""
#     cache_dir = os.path.join(source_dir, CACHE_DIR_NAME)
#     os.makedirs(cache_dir, exist_ok=True)
#     return cache_dir


# def _get_gcs_cache_dir(account_name: str) -> str:
#     """Get/create cache directory for GCS account data."""
#     base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
#     cache_dir = os.path.join(base_dir, "data", CACHE_DIR_NAME, account_name)
#     os.makedirs(cache_dir, exist_ok=True)
#     return cache_dir


# def _check_local_cache(filepath: str, cache_dir: str):
#     """Return cached text if cache file exists and is newer than source."""
#     filename = os.path.basename(filepath)
#     cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
#     if not os.path.exists(cache_path):
#         return None
#     if os.path.getmtime(cache_path) >= os.path.getmtime(filepath):
#         try:
#             with open(cache_path, "r", encoding="utf-8") as f:
#                 print(f"  [Cache hit] {filename}")
#                 return f.read()
#         except Exception:
#             pass
#     return None


# def _check_gcs_cache(filename: str, cache_dir: str):
#     """Return cached text for a GCS blob if available."""
#     cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
#     if os.path.exists(cache_path):
#         try:
#             with open(cache_path, "r", encoding="utf-8") as f:
#                 print(f"  [Cache hit] {filename}")
#                 return f.read()
#         except Exception:
#             pass
#     return None


# def _save_to_cache(cache_dir: str, filename: str, content: str):
#     """Save extracted text to cache file."""
#     try:
#         cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
#         with open(cache_path, "w", encoding="utf-8") as f:
#             f.write(content)
#     except Exception:
#         pass


# # ── Vision & file readers ────────────────────────────────────────────────────

# def _vision_extract_from_images(image_parts: list, source_label: str) -> str:
#     """Send all images to Gemini Vision in a single batched API call."""
#     _ensure_vertexai()
#     model = GenerativeModel(VISION_MODEL)

#     # Build multi-image content for a single API call
#     content_parts = []
#     for img_bytes, mime_type in image_parts:
#         content_parts.append(Part.from_data(img_bytes, mime_type=mime_type))

#     content_parts.append(
#         f"You are given {len(image_parts)} page/image(s) from a document. "
#         "Extract ALL text, numbers, tables, metrics, and data from every page. "
#         "Output a '--- Page N ---' header before each page's content. "
#         "Preserve table structure using | column separators and newlines for rows. "
#         "Include every number, label, percentage, date, and KPI visible."
#     )

#     try:
#         response = model.generate_content(
#             content_parts,
#             generation_config={"temperature": 0.1, "max_output_tokens": 65536},
#         )
#         if response.text:
#             return f"[Extracted via Vision API from {source_label}]\n{response.text}"
#     except Exception as e:
#         # Batch call failed — fall back to sequential per-page extraction
#         print(f"  [Vision batch failed for {source_label}: {e}] Trying sequential...")
#         all_text = []
#         for i, (img_bytes, mime_type) in enumerate(image_parts):
#             try:
#                 image_part = Part.from_data(img_bytes, mime_type=mime_type)
#                 resp = model.generate_content(
#                     [
#                         image_part,
#                         "Extract ALL text, numbers, tables, metrics, and data from this image. "
#                         "Preserve table structure using | column separators and newlines for rows. "
#                         "Include every number, label, percentage, date, and KPI visible."
#                     ],
#                     generation_config={"temperature": 0.1, "max_output_tokens": 8192},
#                 )
#                 if resp.text:
#                     all_text.append(f"\n--- Page/Image {i+1} ---\n{resp.text}")
#             except Exception as page_e:
#                 all_text.append(f"\n--- Page/Image {i+1} ---\n[Vision error: {str(page_e)}]")
#         if all_text:
#             return f"[Extracted via Vision API from {source_label}]\n" + "\n".join(all_text)

#     return f"[Vision API could not extract content from {source_label}]"


# def _read_pdf_with_vision(filepath: str) -> str:
#     """Fallback: render PDF pages as images via PyMuPDF, send to Gemini Vision."""
#     if not FITZ_AVAILABLE or not VERTEXAI_AVAILABLE:
#         return "[Vision fallback unavailable — install pymupdf and google-cloud-aiplatform]"
#     try:
#         doc = fitz.open(filepath)
#         image_parts = []
#         for page_num in range(min(len(doc), MAX_VISION_PAGES)):
#             page = doc[page_num]
#             pix = page.get_pixmap(dpi=100)
#             img_bytes = pix.tobytes("png")
#             image_parts.append((img_bytes, "image/png"))
#         doc.close()
#         return _vision_extract_from_images(image_parts, os.path.basename(filepath))
#     except Exception as e:
#         return f"[Vision PDF fallback failed: {str(e)}]"


# def _read_docx_with_vision(filepath: str) -> str:
#     """Fallback: extract embedded images from DOCX, send to Gemini Vision."""
#     if not VERTEXAI_AVAILABLE:
#         return "[Vision fallback unavailable — install google-cloud-aiplatform]"
#     try:
#         image_parts = []
#         with zipfile.ZipFile(filepath) as z:
#             image_files = sorted([
#                 f for f in z.namelist()
#                 if f.startswith('word/media/')
#                 and f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.tiff', '.emf'))
#             ])
#             for img_file in image_files[:MAX_VISION_PAGES]:
#                 img_bytes = z.read(img_file)
#                 ext = img_file.rsplit('.', 1)[-1].lower()
#                 mime_map = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png',
#                             'gif': 'image/gif', 'bmp': 'image/bmp', 'tiff': 'image/tiff', 'emf': 'image/emf'}
#                 mime = mime_map.get(ext, f'image/{ext}')
#                 image_parts.append((img_bytes, mime))

#         if not image_parts:
#             return "[No embedded images found in DOCX]"
#         return _vision_extract_from_images(image_parts, os.path.basename(filepath))
#     except Exception as e:
#         return f"[DOCX Vision fallback failed: {str(e)}]"


# def _read_pdf(filepath: str) -> str:
#     """Extract text from PDF file. Uses fitz (PyMuPDF) for speed, falls back to PyPDF2, then Vision API."""
#     text = ""
#     try:
#         if FITZ_AVAILABLE:
#             doc = fitz.open(filepath)
#             parts = []
#             for page in doc:
#                 parts.append(page.get_text())
#             doc.close()
#             text = "\n".join(parts)
#         else:
#             with open(filepath, "rb") as f:
#                 reader = PyPDF2.PdfReader(f)
#                 for page in reader.pages:
#                     extracted = page.extract_text()
#                     if extracted:
#                         text += extracted + "\n"

#         if len(text.strip()) >= MIN_TEXT_THRESHOLD:
#             return text

#         # Text extraction yielded very little — try Vision API fallback
#         print(f"  [Vision fallback] PDF text too short ({len(text.strip())} chars), using Vision API for {os.path.basename(filepath)}")
#         vision_result = _read_pdf_with_vision(filepath)
#         if vision_result and not vision_result.startswith("[Vision"):
#             return vision_result
#         # If vision also failed, return whatever we have
#         return vision_result if len(text.strip()) == 0 else text
#     except Exception as e:
#         return f"[ERROR reading PDF: {str(e)}]"


# def _read_docx(filepath: str) -> str:
#     """Extract text from Word document. Falls back to Vision API for image-heavy docs."""
#     if not DOCX_AVAILABLE:
#         return "[python-docx not installed - cannot read .docx files]"
#     try:
#         doc = DocxDocument(filepath)
#         paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]

#         # Also extract text from tables
#         for table in doc.tables:
#             for row in table.rows:
#                 row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
#                 if row_text:
#                     paragraphs.append(row_text)

#         text = "\n".join(paragraphs) if paragraphs else ""

#         if len(text.strip()) >= MIN_TEXT_THRESHOLD:
#             return text

#         # Text extraction yielded very little — try Vision API on embedded images
#         print(f"  [Vision fallback] DOCX text too short ({len(text.strip())} chars), using Vision API for {os.path.basename(filepath)}")
#         vision_result = _read_docx_with_vision(filepath)
#         if vision_result and not vision_result.startswith("[Vision") and not vision_result.startswith("[No embedded"):
#             return vision_result
#         return vision_result if len(text.strip()) == 0 else text
#     except Exception as e:
#         return f"[ERROR reading DOCX: {str(e)}]"


# def _read_xlsx(filepath: str) -> str:
#     """Extract text from Excel spreadsheet."""
#     if not XLSX_AVAILABLE:
#         return "[openpyxl not installed - cannot read .xlsx files]"
#     try:
#         wb = load_workbook(filepath, data_only=True)
#         all_text = []

#         for sheet_name in wb.sheetnames:
#             sheet = wb[sheet_name]
#             all_text.append(f"\n=== Sheet: {sheet_name} ===")

#             for row in sheet.iter_rows(values_only=True):
#                 # Filter out None values and convert to strings
#                 row_values = [str(cell) if cell is not None else "" for cell in row]
#                 if any(v.strip() for v in row_values):
#                     all_text.append(" | ".join(row_values))

#         return "\n".join(all_text) if all_text else "[Spreadsheet was empty]"
#     except Exception as e:
#         return f"[ERROR reading XLSX: {str(e)}]"


# def _read_pptx(filepath: str) -> str:
#     """Extract text from PowerPoint presentation."""
#     if not PPTX_AVAILABLE:
#         return "[python-pptx not installed - cannot read .pptx files]"
#     try:
#         prs = Presentation(filepath)
#         all_text = []

#         for slide_num, slide in enumerate(prs.slides, 1):
#             slide_text = [f"\n=== Slide {slide_num} ==="]

#             for shape in slide.shapes:
#                 if shape.has_text_frame:
#                     for paragraph in shape.text_frame.paragraphs:
#                         text = paragraph.text.strip()
#                         if text:
#                             slide_text.append(text)

#                 # Extract from tables in slides
#                 if shape.has_table:
#                     for row in shape.table.rows:
#                         row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
#                         if row_text:
#                             slide_text.append(row_text)

#             if len(slide_text) > 1:  # More than just the header
#                 all_text.extend(slide_text)

#         return "\n".join(all_text) if all_text else "[Presentation was empty]"
#     except Exception as e:
#         return f"[ERROR reading PPTX: {str(e)}]"


# def _read_txt(filepath: str) -> str:
#     """Read plain text file."""
#     try:
#         with open(filepath, "r", encoding="utf-8") as f:
#             return f.read()
#     except UnicodeDecodeError:
#         # Try with different encoding
#         try:
#             with open(filepath, "r", encoding="latin-1") as f:
#                 return f.read()
#         except Exception as e:
#             return f"[ERROR reading TXT: {str(e)}]"
#     except Exception as e:
#         return f"[ERROR reading TXT: {str(e)}]"


# def _read_single_file(filepath: str) -> str:
#     """Dispatch to the correct reader based on file extension."""
#     ext = os.path.splitext(filepath)[1].lower()
#     if ext == ".pdf":
#         return _read_pdf(filepath)
#     elif ext == ".docx":
#         return _read_docx(filepath)
#     elif ext == ".xlsx":
#         return _read_xlsx(filepath)
#     elif ext == ".pptx":
#         return _read_pptx(filepath)
#     elif ext in (".txt", ".json"):
#         return _read_txt(filepath)
#     return f"[Unsupported file type: {ext}]"


# def _process_files_in_dir(directory: str, source_label: str) -> str:
#     """Read all supported files using parallel processing and caching."""
#     supported_extensions = {'.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.json'}
#     cache_dir = _get_local_cache_dir(directory)

#     # Collect files to process
#     files_to_process = []
#     for filename in sorted(os.listdir(directory)):
#         filepath = os.path.join(directory, filename)
#         if os.path.isdir(filepath) or filename.startswith('.'):
#             continue
#         ext = os.path.splitext(filename)[1].lower()
#         if ext not in supported_extensions:
#             continue
#         files_to_process.append((filename, filepath))

#     if not files_to_process:
#         return None

#     def _process_one(item):
#         filename, filepath = item
#         cached = _check_local_cache(filepath, cache_dir)
#         if cached is not None:
#             return cached
#         content = _read_single_file(filepath)
#         _save_to_cache(cache_dir, filename, content)
#         return content

#     # Process files in parallel
#     results = {}
#     with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
#         future_to_file = {
#             executor.submit(_process_one, item): item[0]
#             for item in files_to_process
#         }
#         for future in as_completed(future_to_file):
#             filename = future_to_file[future]
#             try:
#                 results[filename] = future.result()
#             except Exception as e:
#                 results[filename] = f"[ERROR: {str(e)}]"

#     # Build output in original sorted order
#     all_content = []
#     skipped = 0
#     for filename, filepath in files_to_process:
#         if _is_generic_file(filename):
#             all_content.append(f"\n--- FILE: {filename} — [Skipped: generic Coupa reference material] ---")
#             skipped += 1
#             continue
#         all_content.append(f"\n{'='*60}")
#         all_content.append(f"FILE: {filename} ({source_label})")
#         all_content.append(f"{'='*60}\n")
#         all_content.append(results.get(filename, "[No content]"))

#     summary = f"\n{'='*60}\nSUMMARY: Processed {len(files_to_process)} file(s) from {source_label} ({skipped} generic skipped)\n{'='*60}\n"
#     return summary + "".join(all_content)


# def list_available_accounts() -> str:
#     """
#     Lists all available customer accounts that have data files uploaded.

#     Reads exclusively from the GCS bucket under account_details/.
#     Each subfolder name represents an account (e.g., 'caseys', 'amazon').

#     Returns:
#         str: A list of available account folder names, or an error message.
#     """
#     if not GCS_AVAILABLE:
#         return "ERROR: GCS client is not available. Install google-cloud-storage to read account data."

#     accounts = []
#     bucket_name = os.environ.get("GCS_BUCKET_NAME", "coupa-harvest-finance-v2")
#     try:
#         client = storage.Client()
#         bucket = client.bucket(bucket_name)
#         # List "subdirectories" under account_details/
#         blobs = bucket.list_blobs(prefix="account_details/", delimiter="/")
#         # Consume the iterator to populate prefixes
#         _ = list(blobs)
#         for prefix in blobs.prefixes:
#             folder = prefix.replace("account_details/", "").strip("/")
#             if folder:
#                 accounts.append(folder)
#     except Exception as e:
#         return f"ERROR: Could not list accounts from GCS gs://{bucket_name}/account_details/: {str(e)}"

#     if not accounts:
#         return f"No accounts found in gs://{bucket_name}/account_details/. Create a subfolder per account and upload the data files inside it."

#     account_list = "\n".join(f"  - {a}" for a in sorted(accounts))
#     return f"Available accounts (GCS gs://{bucket_name}/account_details/):\n{account_list}\n\nUse read_account_data with one of these account names."


# def read_account_data(account_name: str) -> str:
#     """
#     Reads all supported files for a specific customer account.

#     Reads exclusively from the GCS bucket at account_details/{account_name}/.

#     Args:
#         account_name: The account folder name (e.g., 'caseys', 'amazon').

#     Returns:
#         str: Concatenated content from all files for that account.
#     """
#     if not GCS_AVAILABLE:
#         return "ERROR: GCS client is not available. Install google-cloud-storage to read account data."

#     result = _read_account_from_gcs(account_name)
#     if not result:
#         return f"ERROR: Account '{account_name}' not found or has no supported files in GCS. Call list_available_accounts to see valid account names."
#     return result


# def _read_account_from_gcs(account_name: str) -> str:
#     """Read all files for an account from GCS, backed by a GCS-stored extraction cache.

#     Caching logic (cache lives in the same account folder in GCS):
#       1. If the extraction cache (GCS_EXTRACTED_CACHE_NAME) exists AND is newer
#          than every data file in the folder -> download and return it directly.
#       2. If any data file is newer than the cache, OR the cache is missing ->
#          re-extract all data files, upload the combined result back to GCS as
#          the cache, and return it.
#     """
#     if not GCS_AVAILABLE:
#         return None

#     bucket_name = os.environ.get("GCS_BUCKET_NAME", "coupa-harvest-finance-v2")
#     prefix = f"account_details/{account_name}/"
#     cache_blob_name = f"{prefix}{GCS_EXTRACTED_CACHE_NAME}"
#     print(f"[read_account_data] account='{account_name}' source=gs://{bucket_name}/{prefix}")

#     try:
#         client = storage.Client()
#         bucket = client.bucket(bucket_name)
#         blobs = list(bucket.list_blobs(prefix=prefix))
#         print(f"[read_account_data] STEP 1 — listed {len(blobs)} blob(s) under {prefix}")

#         if not blobs:
#             print(f"[read_account_data] STEP 1 — no blobs found; nothing to read")
#             return None

#         supported_extensions = {'.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.json'}

#         # Separate the extraction cache blob from the actual data blobs.
#         cache_blob = None
#         data_blobs = []  # list of (blob, filename, ext)
#         for blob in blobs:
#             if blob.name.endswith('/'):
#                 continue
#             # The extraction cache itself is never treated as a data file.
#             if blob.name == cache_blob_name:
#                 cache_blob = blob
#                 continue
#             filename = os.path.basename(blob.name)
#             ext = os.path.splitext(filename)[1].lower()
#             if ext not in supported_extensions:
#                 continue
#             data_blobs.append((blob, filename, ext))

#         print(
#             f"[read_account_data] STEP 2 — {len(data_blobs)} data file(s); "
#             f"extraction cache {'PRESENT' if cache_blob is not None else 'ABSENT'}"
#         )

#         if not data_blobs:
#             print(f"[read_account_data] STEP 2 — no supported data files; nothing to read")
#             return None

#         # ── STEP 3. Try the existing GCS cache, validated by timestamp ─────────
#         if cache_blob is not None:
#             cache_time = cache_blob.updated
#             data_times = [b.updated for b, _, _ in data_blobs if b.updated is not None]
#             newest_data_time = max(data_times) if data_times else None
#             print(
#                 f"[read_account_data] STEP 3 — cache updated={cache_time}; "
#                 f"newest data file updated={newest_data_time}"
#             )
#             if (
#                 cache_time is not None
#                 and newest_data_time is not None
#                 and cache_time >= newest_data_time
#             ):
#                 try:
#                     cached_text = cache_blob.download_as_text()
#                     print(
#                         f"[read_account_data] STEP 3 — CACHE HIT: cache is newer than all "
#                         f"{len(data_blobs)} data file(s) — returning cached extraction "
#                         f"({len(cached_text)} chars)"
#                     )
#                     return cached_text
#                 except Exception as e:
#                     print(f"[read_account_data] STEP 3 — cache read FAILED ({e}); re-extracting...")
#             else:
#                 print(
#                     f"[read_account_data] STEP 3 — CACHE STALE: a data file is newer than "
#                     f"{GCS_EXTRACTED_CACHE_NAME} — re-extracting..."
#                 )
#         else:
#             print(f"[read_account_data] STEP 3 — no cache file present — extracting fresh...")

#         # ── STEP 4. (Re)build the extraction from all data files ───────────────
#         print(f"[read_account_data] STEP 4 — extracting {len(data_blobs)} file(s) in parallel (max_workers={MAX_WORKERS})...")
#         def _process_blob(item):
#             blob, filename, ext = item
#             with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
#                 tmp_name = tmp.name
#             try:
#                 blob.download_to_filename(tmp_name)
#                 return _read_single_file(tmp_name)
#             finally:
#                 try:
#                     os.unlink(tmp_name)
#                 except OSError:
#                     pass

#         results = {}
#         with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
#             future_map = {
#                 executor.submit(_process_blob, item): item[1]
#                 for item in data_blobs
#             }
#             for future in as_completed(future_map):
#                 fname = future_map[future]
#                 try:
#                     results[fname] = future.result()
#                 except Exception as e:
#                     results[fname] = f"[ERROR: {str(e)}]"
#         print(f"[read_account_data] STEP 4 — extraction complete for {len(results)} file(s)")

#         # Build output in order
#         all_content = []
#         skipped = 0
#         for blob, filename, ext in data_blobs:
#             if _is_generic_file(filename):
#                 all_content.append(f"\n--- FILE: {filename} — [Skipped: generic Coupa reference material] ---")
#                 skipped += 1
#                 continue
#             all_content.append(f"\n{'='*60}")
#             all_content.append(f"FILE: {filename} (from GCS)")
#             all_content.append(f"{'='*60}\n")
#             all_content.append(results.get(filename, "[No content]"))

#         summary = f"\n{'='*60}\nSUMMARY: Processed {len(data_blobs)} file(s) from GCS gs://{bucket_name}/{prefix} ({skipped} generic skipped)\n{'='*60}\n"
#         combined = summary + "".join(all_content)

#         # ── STEP 5. Save the combined extraction back to GCS for next time ─────
#         try:
#             bucket.blob(cache_blob_name).upload_from_string(
#                 combined, content_type="text/plain; charset=utf-8"
#             )
#             print(f"[read_account_data] STEP 5 — cache written → gs://{bucket_name}/{cache_blob_name} ({len(combined)} chars)")
#         except Exception as e:
#             print(f"[read_account_data] STEP 5 — cache write FAILED ({e}); returning extracted content without caching")

#         print(f"[read_account_data] STEP 6 — returning {len(combined)} chars to agent")
#         return combined

#     except Exception as e:
#         print(f"[read_account_data] ERROR for account '{account_name}': {str(e)}")
#         return None

# # import os
# # import io
# # import tempfile
# # import zipfile
# # import hashlib
# # from concurrent.futures import ThreadPoolExecutor, as_completed
# # import PyPDF2

# # # Try to import GCS client
# # try:
# #     from google.cloud import storage
# #     GCS_AVAILABLE = True
# # except ImportError:
# #     GCS_AVAILABLE = False

# # # Optional imports with fallbacks
# # try:
# #     from docx import Document as DocxDocument
# #     DOCX_AVAILABLE = True
# # except ImportError:
# #     DOCX_AVAILABLE = False

# # try:
# #     from openpyxl import load_workbook
# #     XLSX_AVAILABLE = True
# # except ImportError:
# #     XLSX_AVAILABLE = False

# # try:
# #     from pptx import Presentation
# #     PPTX_AVAILABLE = True
# # except ImportError:
# #     PPTX_AVAILABLE = False

# # try:
# #     import fitz  # PyMuPDF
# #     FITZ_AVAILABLE = True
# # except ImportError:
# #     FITZ_AVAILABLE = False

# # try:
# #     import vertexai
# #     from vertexai.generative_models import GenerativeModel, Part
# #     VERTEXAI_AVAILABLE = True
# # except ImportError:
# #     VERTEXAI_AVAILABLE = False

# # # Minimum chars threshold — below this, fall back to Vision API
# # MIN_TEXT_THRESHOLD = 500
# # # Max pages/images to send to Vision API
# # MAX_VISION_PAGES = 10
# # # Vision model (2.0-flash is 3-4x faster than 2.5-flash for extraction)
# # VISION_MODEL = "gemini-2.0-flash"

# # # Parallel processing
# # MAX_WORKERS = 6
# # # Cache directory name (created inside each account data folder)
# # CACHE_DIR_NAME = ".extraction_cache"

# # # Generic Coupa reference files — same content for every customer.
# # # Skipped to reduce token count (~73K chars saved per account).
# # GENERIC_SKIP_PATTERNS = [
# #     "UBP_Sales_Enablement",
# #     "UBP+Compose_Pricing",
# #     "Compose_FastTrack",
# #     "CLT_-_UBP",
# # ]


# # def _is_generic_file(filename: str) -> bool:
# #     """Return True if filename matches a known generic Coupa reference deck."""
# #     name_lower = filename.lower().replace(" ", "_")
# #     return any(pat.lower() in name_lower for pat in GENERIC_SKIP_PATTERNS)


# # def _ensure_vertexai():
# #     """Ensure Vertex AI is initialized for Vision API calls."""
# #     try:
# #         project = os.environ.get("GOOGLE_CLOUD_PROJECT", os.environ.get("PROJECT_ID", ""))
# #         location = os.environ.get("GOOGLE_CLOUD_LOCATION", os.environ.get("CLOUD_ML_REGION", "us-central1"))
# #         if project:
# #             vertexai.init(project=project, location=location)
# #     except Exception:
# #         pass


# # # ── Caching helpers ──────────────────────────────────────────────────────────

# # def _sanitize_cache_name(filename: str) -> str:
# #     """Create a safe cache filename."""
# #     return filename.replace(" ", "_").replace("\u2019", "").replace("'", "")


# # def _get_local_cache_dir(source_dir: str) -> str:
# #     """Get/create cache directory inside a source directory."""
# #     cache_dir = os.path.join(source_dir, CACHE_DIR_NAME)
# #     os.makedirs(cache_dir, exist_ok=True)
# #     return cache_dir


# # def _get_gcs_cache_dir(account_name: str) -> str:
# #     """Get/create cache directory for GCS account data."""
# #     base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# #     cache_dir = os.path.join(base_dir, "data", CACHE_DIR_NAME, account_name)
# #     os.makedirs(cache_dir, exist_ok=True)
# #     return cache_dir


# # def _check_local_cache(filepath: str, cache_dir: str):
# #     """Return cached text if cache file exists and is newer than source."""
# #     filename = os.path.basename(filepath)
# #     cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
# #     if not os.path.exists(cache_path):
# #         return None
# #     if os.path.getmtime(cache_path) >= os.path.getmtime(filepath):
# #         try:
# #             with open(cache_path, "r", encoding="utf-8") as f:
# #                 print(f"  [Cache hit] {filename}")
# #                 return f.read()
# #         except Exception:
# #             pass
# #     return None


# # def _check_gcs_cache(filename: str, cache_dir: str):
# #     """Return cached text for a GCS blob if available."""
# #     cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
# #     if os.path.exists(cache_path):
# #         try:
# #             with open(cache_path, "r", encoding="utf-8") as f:
# #                 print(f"  [Cache hit] {filename}")
# #                 return f.read()
# #         except Exception:
# #             pass
# #     return None


# # def _save_to_cache(cache_dir: str, filename: str, content: str):
# #     """Save extracted text to cache file."""
# #     try:
# #         cache_path = os.path.join(cache_dir, _sanitize_cache_name(filename) + ".txt")
# #         with open(cache_path, "w", encoding="utf-8") as f:
# #             f.write(content)
# #     except Exception:
# #         pass


# # # ── Vision & file readers ────────────────────────────────────────────────────

# # def _vision_extract_from_images(image_parts: list, source_label: str) -> str:
# #     """Send all images to Gemini Vision in a single batched API call."""
# #     _ensure_vertexai()
# #     model = GenerativeModel(VISION_MODEL)

# #     # Build multi-image content for a single API call
# #     content_parts = []
# #     for img_bytes, mime_type in image_parts:
# #         content_parts.append(Part.from_data(img_bytes, mime_type=mime_type))

# #     content_parts.append(
# #         f"You are given {len(image_parts)} page/image(s) from a document. "
# #         "Extract ALL text, numbers, tables, metrics, and data from every page. "
# #         "Output a '--- Page N ---' header before each page's content. "
# #         "Preserve table structure using | column separators and newlines for rows. "
# #         "Include every number, label, percentage, date, and KPI visible."
# #     )

# #     try:
# #         response = model.generate_content(
# #             content_parts,
# #             generation_config={"temperature": 0.1, "max_output_tokens": 65536},
# #         )
# #         if response.text:
# #             return f"[Extracted via Vision API from {source_label}]\n{response.text}"
# #     except Exception as e:
# #         # Batch call failed — fall back to sequential per-page extraction
# #         print(f"  [Vision batch failed for {source_label}: {e}] Trying sequential...")
# #         all_text = []
# #         for i, (img_bytes, mime_type) in enumerate(image_parts):
# #             try:
# #                 image_part = Part.from_data(img_bytes, mime_type=mime_type)
# #                 resp = model.generate_content(
# #                     [
# #                         image_part,
# #                         "Extract ALL text, numbers, tables, metrics, and data from this image. "
# #                         "Preserve table structure using | column separators and newlines for rows. "
# #                         "Include every number, label, percentage, date, and KPI visible."
# #                     ],
# #                     generation_config={"temperature": 0.1, "max_output_tokens": 8192},
# #                 )
# #                 if resp.text:
# #                     all_text.append(f"\n--- Page/Image {i+1} ---\n{resp.text}")
# #             except Exception as page_e:
# #                 all_text.append(f"\n--- Page/Image {i+1} ---\n[Vision error: {str(page_e)}]")
# #         if all_text:
# #             return f"[Extracted via Vision API from {source_label}]\n" + "\n".join(all_text)

# #     return f"[Vision API could not extract content from {source_label}]"


# # def _read_pdf_with_vision(filepath: str) -> str:
# #     """Fallback: render PDF pages as images via PyMuPDF, send to Gemini Vision."""
# #     if not FITZ_AVAILABLE or not VERTEXAI_AVAILABLE:
# #         return "[Vision fallback unavailable — install pymupdf and google-cloud-aiplatform]"
# #     try:
# #         doc = fitz.open(filepath)
# #         image_parts = []
# #         for page_num in range(min(len(doc), MAX_VISION_PAGES)):
# #             page = doc[page_num]
# #             pix = page.get_pixmap(dpi=100)
# #             img_bytes = pix.tobytes("png")
# #             image_parts.append((img_bytes, "image/png"))
# #         doc.close()
# #         return _vision_extract_from_images(image_parts, os.path.basename(filepath))
# #     except Exception as e:
# #         return f"[Vision PDF fallback failed: {str(e)}]"


# # def _read_docx_with_vision(filepath: str) -> str:
# #     """Fallback: extract embedded images from DOCX, send to Gemini Vision."""
# #     if not VERTEXAI_AVAILABLE:
# #         return "[Vision fallback unavailable — install google-cloud-aiplatform]"
# #     try:
# #         image_parts = []
# #         with zipfile.ZipFile(filepath) as z:
# #             image_files = sorted([
# #                 f for f in z.namelist()
# #                 if f.startswith('word/media/')
# #                 and f.lower().endswith(('.png', '.jpg', '.jpeg', '.gif', '.bmp', '.tiff', '.emf'))
# #             ])
# #             for img_file in image_files[:MAX_VISION_PAGES]:
# #                 img_bytes = z.read(img_file)
# #                 ext = img_file.rsplit('.', 1)[-1].lower()
# #                 mime_map = {'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png',
# #                             'gif': 'image/gif', 'bmp': 'image/bmp', 'tiff': 'image/tiff', 'emf': 'image/emf'}
# #                 mime = mime_map.get(ext, f'image/{ext}')
# #                 image_parts.append((img_bytes, mime))

# #         if not image_parts:
# #             return "[No embedded images found in DOCX]"
# #         return _vision_extract_from_images(image_parts, os.path.basename(filepath))
# #     except Exception as e:
# #         return f"[DOCX Vision fallback failed: {str(e)}]"


# # def _read_pdf(filepath: str) -> str:
# #     """Extract text from PDF file. Uses fitz (PyMuPDF) for speed, falls back to PyPDF2, then Vision API."""
# #     text = ""
# #     try:
# #         if FITZ_AVAILABLE:
# #             doc = fitz.open(filepath)
# #             parts = []
# #             for page in doc:
# #                 parts.append(page.get_text())
# #             doc.close()
# #             text = "\n".join(parts)
# #         else:
# #             with open(filepath, "rb") as f:
# #                 reader = PyPDF2.PdfReader(f)
# #                 for page in reader.pages:
# #                     extracted = page.extract_text()
# #                     if extracted:
# #                         text += extracted + "\n"

# #         if len(text.strip()) >= MIN_TEXT_THRESHOLD:
# #             return text

# #         # Text extraction yielded very little — try Vision API fallback
# #         print(f"  [Vision fallback] PDF text too short ({len(text.strip())} chars), using Vision API for {os.path.basename(filepath)}")
# #         vision_result = _read_pdf_with_vision(filepath)
# #         if vision_result and not vision_result.startswith("[Vision"):
# #             return vision_result
# #         # If vision also failed, return whatever we have
# #         return vision_result if len(text.strip()) == 0 else text
# #     except Exception as e:
# #         return f"[ERROR reading PDF: {str(e)}]"


# # def _read_docx(filepath: str) -> str:
# #     """Extract text from Word document. Falls back to Vision API for image-heavy docs."""
# #     if not DOCX_AVAILABLE:
# #         return "[python-docx not installed - cannot read .docx files]"
# #     try:
# #         doc = DocxDocument(filepath)
# #         paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        
# #         # Also extract text from tables
# #         for table in doc.tables:
# #             for row in table.rows:
# #                 row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
# #                 if row_text:
# #                     paragraphs.append(row_text)
        
# #         text = "\n".join(paragraphs) if paragraphs else ""
        
# #         if len(text.strip()) >= MIN_TEXT_THRESHOLD:
# #             return text
        
# #         # Text extraction yielded very little — try Vision API on embedded images
# #         print(f"  [Vision fallback] DOCX text too short ({len(text.strip())} chars), using Vision API for {os.path.basename(filepath)}")
# #         vision_result = _read_docx_with_vision(filepath)
# #         if vision_result and not vision_result.startswith("[Vision") and not vision_result.startswith("[No embedded"):
# #             return vision_result
# #         return vision_result if len(text.strip()) == 0 else text
# #     except Exception as e:
# #         return f"[ERROR reading DOCX: {str(e)}]"


# # def _read_xlsx(filepath: str) -> str:
# #     """Extract text from Excel spreadsheet."""
# #     if not XLSX_AVAILABLE:
# #         return "[openpyxl not installed - cannot read .xlsx files]"
# #     try:
# #         wb = load_workbook(filepath, data_only=True)
# #         all_text = []
        
# #         for sheet_name in wb.sheetnames:
# #             sheet = wb[sheet_name]
# #             all_text.append(f"\n=== Sheet: {sheet_name} ===")
            
# #             for row in sheet.iter_rows(values_only=True):
# #                 # Filter out None values and convert to strings
# #                 row_values = [str(cell) if cell is not None else "" for cell in row]
# #                 if any(v.strip() for v in row_values):
# #                     all_text.append(" | ".join(row_values))
        
# #         return "\n".join(all_text) if all_text else "[Spreadsheet was empty]"
# #     except Exception as e:
# #         return f"[ERROR reading XLSX: {str(e)}]"


# # def _read_pptx(filepath: str) -> str:
# #     """Extract text from PowerPoint presentation."""
# #     if not PPTX_AVAILABLE:
# #         return "[python-pptx not installed - cannot read .pptx files]"
# #     try:
# #         prs = Presentation(filepath)
# #         all_text = []
        
# #         for slide_num, slide in enumerate(prs.slides, 1):
# #             slide_text = [f"\n=== Slide {slide_num} ==="]
            
# #             for shape in slide.shapes:
# #                 if shape.has_text_frame:
# #                     for paragraph in shape.text_frame.paragraphs:
# #                         text = paragraph.text.strip()
# #                         if text:
# #                             slide_text.append(text)
                            
# #                 # Extract from tables in slides
# #                 if shape.has_table:
# #                     for row in shape.table.rows:
# #                         row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
# #                         if row_text:
# #                             slide_text.append(row_text)
            
# #             if len(slide_text) > 1:  # More than just the header
# #                 all_text.extend(slide_text)
        
# #         return "\n".join(all_text) if all_text else "[Presentation was empty]"
# #     except Exception as e:
# #         return f"[ERROR reading PPTX: {str(e)}]"


# # def _read_txt(filepath: str) -> str:
# #     """Read plain text file."""
# #     try:
# #         with open(filepath, "r", encoding="utf-8") as f:
# #             return f.read()
# #     except UnicodeDecodeError:
# #         # Try with different encoding
# #         try:
# #             with open(filepath, "r", encoding="latin-1") as f:
# #                 return f.read()
# #         except Exception as e:
# #             return f"[ERROR reading TXT: {str(e)}]"
# #     except Exception as e:
# #         return f"[ERROR reading TXT: {str(e)}]"


# # def _read_single_file(filepath: str) -> str:
# #     """Dispatch to the correct reader based on file extension."""
# #     ext = os.path.splitext(filepath)[1].lower()
# #     if ext == ".pdf":
# #         return _read_pdf(filepath)
# #     elif ext == ".docx":
# #         return _read_docx(filepath)
# #     elif ext == ".xlsx":
# #         return _read_xlsx(filepath)
# #     elif ext == ".pptx":
# #         return _read_pptx(filepath)
# #     elif ext in (".txt", ".json"):
# #         return _read_txt(filepath)
# #     return f"[Unsupported file type: {ext}]"


# # def _process_files_in_dir(directory: str, source_label: str) -> str:
# #     """Read all supported files using parallel processing and caching."""
# #     supported_extensions = {'.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.json'}
# #     cache_dir = _get_local_cache_dir(directory)

# #     # Collect files to process
# #     files_to_process = []
# #     for filename in sorted(os.listdir(directory)):
# #         filepath = os.path.join(directory, filename)
# #         if os.path.isdir(filepath) or filename.startswith('.'):
# #             continue
# #         ext = os.path.splitext(filename)[1].lower()
# #         if ext not in supported_extensions:
# #             continue
# #         files_to_process.append((filename, filepath))

# #     if not files_to_process:
# #         return None

# #     def _process_one(item):
# #         filename, filepath = item
# #         cached = _check_local_cache(filepath, cache_dir)
# #         if cached is not None:
# #             return cached
# #         content = _read_single_file(filepath)
# #         _save_to_cache(cache_dir, filename, content)
# #         return content

# #     # Process files in parallel
# #     results = {}
# #     with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
# #         future_to_file = {
# #             executor.submit(_process_one, item): item[0]
# #             for item in files_to_process
# #         }
# #         for future in as_completed(future_to_file):
# #             filename = future_to_file[future]
# #             try:
# #                 results[filename] = future.result()
# #             except Exception as e:
# #                 results[filename] = f"[ERROR: {str(e)}]"

# #     # Build output in original sorted order
# #     all_content = []
# #     skipped = 0
# #     for filename, filepath in files_to_process:
# #         if _is_generic_file(filename):
# #             all_content.append(f"\n--- FILE: {filename} — [Skipped: generic Coupa reference material] ---")
# #             skipped += 1
# #             continue
# #         all_content.append(f"\n{'='*60}")
# #         all_content.append(f"FILE: {filename} ({source_label})")
# #         all_content.append(f"{'='*60}\n")
# #         all_content.append(results.get(filename, "[No content]"))

# #     summary = f"\n{'='*60}\nSUMMARY: Processed {len(files_to_process)} file(s) from {source_label} ({skipped} generic skipped)\n{'='*60}\n"
# #     return summary + "".join(all_content)


# # def list_available_accounts() -> str:
# #     """
# #     Lists all available customer accounts that have data files uploaded.

# #     Checks GCS bucket (account_details/) first, then falls back to local data/ folder.
# #     Each subfolder name represents an account (e.g., 'caseys', 'amazon').

# #     Returns:
# #         str: A list of available account folder names, or an error message.
# #     """
# #     accounts = []
# #     source = ""

# #     # Try GCS first
# #     if GCS_AVAILABLE:
# #         try:
# #             bucket_name = os.environ.get("GCS_BUCKET_NAME", "coupa-dashboard-outputs")
# #             client = storage.Client()
# #             bucket = client.bucket(bucket_name)
# #             # List "subdirectories" under account_details/
# #             blobs = bucket.list_blobs(prefix="account_details/", delimiter="/")
# #             # Consume the iterator to populate prefixes
# #             _ = list(blobs)
# #             for prefix in blobs.prefixes:
# #                 folder = prefix.replace("account_details/", "").strip("/")
# #                 if folder:
# #                     accounts.append(folder)
# #             if accounts:
# #                 source = f"GCS gs://{bucket_name}/account_details/"
# #         except Exception as e:
# #             print(f"GCS list error: {str(e)}")

# #     # Fall back to local
# #     if not accounts:
# #         base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# #         data_dir = os.path.join(base_dir, "data")
# #         if os.path.exists(data_dir):
# #             for name in sorted(os.listdir(data_dir)):
# #                 if os.path.isdir(os.path.join(data_dir, name)) and not name.startswith('.'):
# #                     accounts.append(name)
# #             if accounts:
# #                 source = f"local data/ folder"

# #     if not accounts:
# #         return "No accounts found. Please create subfolders under account_details/ (GCS) or data/ (local) with account names, and upload files inside them."

# #     account_list = "\n".join(f"  - {a}" for a in accounts)
# #     return f"Available accounts ({source}):\n{account_list}\n\nUse read_account_data with one of these account names."


# # def read_account_data(account_name: str) -> str:
# #     """
# #     Reads all supported files for a specific customer account.

# #     Looks in GCS bucket (account_details/{account_name}/) first, then falls back
# #     to local data/{account_name}/ folder.

# #     Args:
# #         account_name: The account folder name (e.g., 'caseys', 'amazon').

# #     Returns:
# #         str: Concatenated content from all files for that account.
# #     """
# #     # Try GCS first
# #     if GCS_AVAILABLE:
# #         result = _read_account_from_gcs(account_name)
# #         if result:
# #             return result

# #     # Fall back to local
# #     base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# #     account_dir = os.path.join(base_dir, "data", account_name)

# #     if not os.path.exists(account_dir):
# #         return f"ERROR: Account '{account_name}' not found. Call list_available_accounts to see valid account names."

# #     result = _process_files_in_dir(account_dir, f"local data/{account_name}/")
# #     if not result:
# #         return f"ERROR: No supported files found in account folder '{account_name}'."
# #     return result


# # def _read_account_from_gcs(account_name: str) -> str:
# #     """Read all files for a specific account from GCS with caching and parallel processing."""
# #     if not GCS_AVAILABLE:
# #         return None

# #     bucket_name = os.environ.get("GCS_BUCKET_NAME", "coupa-dashboard-outputs")
# #     prefix = f"account_details/{account_name}/"

# #     try:
# #         client = storage.Client()
# #         bucket = client.bucket(bucket_name)
# #         blobs = list(bucket.list_blobs(prefix=prefix))

# #         if not blobs:
# #             return None

# #         supported_extensions = {'.pdf', '.docx', '.xlsx', '.pptx', '.txt', '.json'}
# #         cache_dir = _get_gcs_cache_dir(account_name)

# #         blobs_to_process = []
# #         for blob in blobs:
# #             if blob.name.endswith('/'):
# #                 continue
# #             filename = os.path.basename(blob.name)
# #             ext = os.path.splitext(filename)[1].lower()
# #             if ext not in supported_extensions:
# #                 continue
# #             blobs_to_process.append((blob, filename, ext))

# #         if not blobs_to_process:
# #             return None

# #         def _process_blob(item):
# #             blob, filename, ext = item
# #             # Check cache first (skip download entirely if cached)
# #             cached = _check_gcs_cache(filename, cache_dir)
# #             if cached is not None:
# #                 return cached
# #             # Download and read
# #             with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
# #                 blob.download_to_filename(tmp.name)
# #                 content = _read_single_file(tmp.name)
# #                 os.unlink(tmp.name)
# #             # Cache result
# #             _save_to_cache(cache_dir, filename, content)
# #             return content

# #         # Process blobs in parallel
# #         results = {}
# #         with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
# #             future_map = {
# #                 executor.submit(_process_blob, item): item[1]
# #                 for item in blobs_to_process
# #             }
# #             for future in as_completed(future_map):
# #                 fname = future_map[future]
# #                 try:
# #                     results[fname] = future.result()
# #                 except Exception as e:
# #                     results[fname] = f"[ERROR: {str(e)}]"

# #         # Build output in order
# #         all_content = []
# #         skipped = 0
# #         for blob, filename, ext in blobs_to_process:
# #             if _is_generic_file(filename):
# #                 all_content.append(f"\n--- FILE: {filename} — [Skipped: generic Coupa reference material] ---")
# #                 skipped += 1
# #                 continue
# #             all_content.append(f"\n{'='*60}")
# #             all_content.append(f"FILE: {filename} (from GCS)")
# #             all_content.append(f"{'='*60}\n")
# #             all_content.append(results.get(filename, "[No content]"))

# #         summary = f"\n{'='*60}\nSUMMARY: Processed {len(blobs_to_process)} file(s) from GCS gs://{bucket_name}/{prefix} ({skipped} generic skipped)\n{'='*60}\n"
# #         return summary + "".join(all_content)

# #     except Exception as e:
# #         print(f"GCS read error for account '{account_name}': {str(e)}")
# #         return None
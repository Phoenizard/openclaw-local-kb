#!/usr/bin/env python3
"""
kb_ingest.py — Local Knowledge Base ingestion script for openclaw-local-kb plugin.

Reads files from a source directory, chunks them by type, embeds with OpenAI,
and stores in LanceDB at ~/.openclaw/kb/lancedb.

Usage:
    python kb_ingest.py --source ~/Workplace/SIR-SID --domain research
    python kb_ingest.py --source "~/Documents/Study Materials/SAV Methods" --domain research
    python kb_ingest.py --source ~/Documents/Blog/source/_posts --domain personal
    python kb_ingest.py --source ~/Workplace/WettingDynamic --domain research --rebuild
    python kb_ingest.py --status
"""

import argparse
import hashlib
import json
import os
import random
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Generator

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_DB_PATH = Path.home() / ".openclaw" / "kb" / "lancedb"
TABLE_NAME = "kb_docs"
EMBEDDING_MODEL = "text-embedding-3-small"
VECTOR_DIMS = 1536
EMBED_BATCH_SIZE = 50
MAX_EMBED_RETRIES = 3
CHUNK_OVERLAP = 50       # tokens (approx chars / 4)
MAX_CHUNK_CHARS = 1600   # ~400 tokens
MIN_CHUNK_CHARS = 80     # skip tiny fragments

SKIP_DIRS = {
    "__pycache__", ".git", "node_modules", ".venv", "venv",
    ".pytest_cache", "dist", "build", ".DS_Store", "Output",
    "AlemodResult",  # binary HDF5 results
}
SKIP_EXTENSIONS = {
    ".hdf5", ".h5", ".pkl", ".png", ".jpg", ".jpeg", ".gif",
    ".svg", ".ico", ".woff", ".ttf", ".eot", ".zip", ".tar",
    ".gz", ".DS_Store", ".lock", ".pyc",
}
SUPPORTED_EXTENSIONS = {".md", ".py", ".txt", ".pdf", ".ipynb", ".rst"}


# ─────────────────────────────────────────────────────────────────────────────
# Chunking helpers
# ─────────────────────────────────────────────────────────────────────────────

def chunk_by_paragraph(text: str, source_hint: str = "") -> list[dict]:
    """Split plain text into overlapping paragraph chunks."""
    paragraphs = re.split(r"\n{2,}", text.strip())
    chunks = []
    current = []
    current_len = 0

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue
        if current_len + len(para) > MAX_CHUNK_CHARS and current:
            chunk_text = "\n\n".join(current)
            if len(chunk_text) >= MIN_CHUNK_CHARS:
                chunks.append({"text": chunk_text, "chunk_id": f"para:{len(chunks)}"})
            # overlap: keep last paragraph
            current = current[-1:]
            current_len = len(current[0]) if current else 0
        current.append(para)
        current_len += len(para)

    if current:
        chunk_text = "\n\n".join(current)
        if len(chunk_text) >= MIN_CHUNK_CHARS:
            chunks.append({"text": chunk_text, "chunk_id": f"para:{len(chunks)}"})

    return chunks


def chunk_markdown(text: str) -> list[dict]:
    """Split markdown by H2/H3 headings, keep heading with its content."""
    # Split on H1/H2/H3
    sections = re.split(r"(?m)^(#{1,3} .+)$", text)
    chunks = []
    current_heading = ""
    current_body = []

    for part in sections:
        if re.match(r"^#{1,3} ", part):
            # flush previous
            if current_body:
                body = "\n".join(current_body).strip()
                full = f"{current_heading}\n{body}".strip() if current_heading else body
                if len(full) >= MIN_CHUNK_CHARS:
                    for sub in _split_if_large(full, current_heading):
                        chunks.append(sub)
            current_heading = part.strip()
            current_body = []
        else:
            current_body.append(part)

    # flush last
    if current_body:
        body = "\n".join(current_body).strip()
        full = f"{current_heading}\n{body}".strip() if current_heading else body
        if len(full) >= MIN_CHUNK_CHARS:
            for sub in _split_if_large(full, current_heading):
                chunks.append(sub)

    if not chunks:
        # fallback to paragraph chunking
        return chunk_by_paragraph(text)

    # assign chunk_ids from headings
    for i, chunk in enumerate(chunks):
        heading_match = re.match(r"#+\s*(.+)", chunk["text"])
        heading_slug = re.sub(r"\W+", "-", heading_match.group(1).lower()) if heading_match else str(i)
        chunk["chunk_id"] = f"section:{heading_slug}"

    return chunks


def _split_if_large(text: str, heading: str) -> list[dict]:
    """If a section is too large, split by paragraph, prepend heading."""
    if len(text) <= MAX_CHUNK_CHARS:
        return [{"text": text, "chunk_id": ""}]
    paras = chunk_by_paragraph(text)
    result = []
    for i, p in enumerate(paras):
        full = f"{heading}\n{p['text']}" if heading and i > 0 else p["text"]
        result.append({"text": full, "chunk_id": p["chunk_id"]})
    return result


def chunk_python(text: str) -> list[dict]:
    """Split Python file by top-level function/class definitions."""
    lines = text.splitlines()
    chunks = []
    current_block: list[str] = []
    current_name = "module-level"
    in_func = False

    def flush():
        nonlocal current_block, current_name
        block = "\n".join(current_block).strip()
        if len(block) >= MIN_CHUNK_CHARS:
            chunks.append({"text": block, "chunk_id": f"func:{current_name}"})
        current_block = []

    for line in lines:
        match = re.match(r"^(def |class )(\w+)", line)
        if match:
            flush()
            current_name = match.group(2)
            in_func = True
        current_block.append(line)

    flush()

    if not chunks:
        return chunk_by_paragraph(text)
    return chunks


def chunk_pdf(path: Path) -> list[dict]:
    """Extract text from PDF and chunk by paragraph."""
    try:
        import fitz  # PyMuPDF
    except ImportError:
        print("  [warn] pymupdf not installed, skipping PDF. Run: pip install pymupdf")
        return []

    doc = fitz.open(str(path))
    full_text = "\n\n".join(
        page.get_text("text") for page in doc
    )
    doc.close()

    if not full_text.strip():
        return []

    return chunk_by_paragraph(full_text)


def chunk_notebook(path: Path) -> list[dict]:
    """Extract code + markdown cells from Jupyter notebook."""
    try:
        import nbformat
    except ImportError:
        print("  [warn] nbformat not installed, skipping .ipynb. Run: pip install nbformat")
        return []

    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        nb = nbformat.read(f, as_version=4)

    chunks = []
    for i, cell in enumerate(nb.cells):
        source = cell.source.strip()
        if not source or len(source) < MIN_CHUNK_CHARS:
            continue
        cell_type = cell.cell_type  # "code" or "markdown"
        chunks.append({
            "text": source,
            "chunk_id": f"cell:{i}:{cell_type}",
        })
    return chunks


def read_and_chunk(path: Path) -> list[dict]:
    """Dispatch to the right chunker based on file extension."""
    ext = path.suffix.lower()

    if ext == ".pdf":
        return chunk_pdf(path)

    if ext == ".ipynb":
        return chunk_notebook(path)

    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception as e:
        print(f"  [warn] Cannot read {path}: {e}")
        return []

    if not text.strip():
        return []

    if ext == ".py":
        return chunk_python(text)
    if ext in {".md", ".rst"}:
        return chunk_markdown(text)
    # .txt and others
    return chunk_by_paragraph(text)


# ─────────────────────────────────────────────────────────────────────────────
# File walking
# ─────────────────────────────────────────────────────────────────────────────

def walk_files(root: Path, exclude_names: set[str] | None = None) -> Generator[Path, None, None]:
    exclude_names = exclude_names or set()
    for dirpath, dirnames, filenames in os.walk(root):
        # Prune unwanted directories in-place.
        kept_dirnames = []
        for d in dirnames:
            full_dir = Path(dirpath) / d
            if d in exclude_names:
                print(f"  [skip] {full_dir} (excluded by --exclude)")
                continue
            if d in SKIP_DIRS or d.startswith("."):
                continue
            kept_dirnames.append(d)
        dirnames[:] = kept_dirnames

        for fname in filenames:
            p = Path(dirpath) / fname
            if fname in exclude_names:
                print(f"  [skip] {p} (excluded by --exclude)")
                continue
            if p.suffix.lower() in SUPPORTED_EXTENSIONS:
                yield p


def infer_project(path: Path, root: Path) -> str:
    """Best-effort project name from path."""
    try:
        rel = path.relative_to(root)
        parts = rel.parts
        if parts:
            return parts[0] if len(parts) > 1 else root.name
    except ValueError:
        pass
    return root.name


def infer_type(path: Path) -> str:
    ext = path.suffix.lower()
    if ext == ".pdf":
        return "paper"
    if ext == ".py":
        return "code"
    if ext in {".md", ".rst", ".txt"}:
        # heuristic: PROGRESS, EXPERIMENT, summary → experiment/note
        name = path.stem.upper()
        if any(k in name for k in ["PROGRESS", "EXPERIMENT", "RESULT", "SUMMARY"]):
            return "experiment"
        if any(k in name for k in ["BLOG", "POST"]):
            return "blog"
        return "note"
    if ext == ".ipynb":
        return "code"
    return "note"


# ─────────────────────────────────────────────────────────────────────────────
# Embedding
# ─────────────────────────────────────────────────────────────────────────────

def get_openai_client():
    import openai
    api_key = os.environ.get("OPENAI_API_KEY", "")
    if not api_key:
        print("ERROR: OPENAI_API_KEY environment variable not set.")
        sys.exit(1)
    return openai.OpenAI(api_key=api_key)


def _is_retryable_openai_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None) or getattr(exc, "http_status", None)
    if status_code in {429, 500, 502, 503, 504}:
        return True

    name = exc.__class__.__name__
    if name in {"RateLimitError", "APITimeoutError", "APIConnectionError", "InternalServerError"}:
        return True

    message = str(exc).lower()
    return any(k in message for k in ["rate limit", "timeout", "temporar", "connection reset", "503"])


def embed_batch(client, texts: list[str], model: str = EMBEDDING_MODEL) -> list[list[float]]:
    """Embed one batch of texts with bounded exponential-backoff retries."""
    batch = [t[:8000] for t in texts]

    for attempt in range(1, MAX_EMBED_RETRIES + 1):
        try:
            resp = client.embeddings.create(model=model, input=batch)
            return [d.embedding for d in resp.data]
        except Exception as exc:
            if attempt >= MAX_EMBED_RETRIES or not _is_retryable_openai_error(exc):
                raise
            backoff_seconds = (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            print(
                f"  [retry] OpenAI embedding failed (attempt {attempt}/{MAX_EMBED_RETRIES}): "
                f"{exc}. Retrying in {backoff_seconds:.1f}s..."
            )
            time.sleep(backoff_seconds)

    return []


# ─────────────────────────────────────────────────────────────────────────────
# LanceDB
# ─────────────────────────────────────────────────────────────────────────────

def get_or_create_table(db_path: Path):
    """Open or create the kb_docs table."""
    import lancedb
    import pyarrow as pa

    db_path.mkdir(parents=True, exist_ok=True)
    db = lancedb.connect(str(db_path))

    schema = pa.schema([
        pa.field("id", pa.string()),
        pa.field("text", pa.string()),
        pa.field("vector", pa.list_(pa.float32(), VECTOR_DIMS)),
        pa.field("source", pa.string()),
        pa.field("project", pa.string()),
        pa.field("domain", pa.string()),
        pa.field("type", pa.string()),
        pa.field("chunk_id", pa.string()),
        pa.field("created_at", pa.int64()),
    ])

    if TABLE_NAME in _get_table_names(db):
        table = db.open_table(TABLE_NAME)
    else:
        try:
            table = db.create_table(TABLE_NAME, schema=schema)
        except ValueError as e:
            # LanceDB can raise "already exists" even if list pagination/shape missed it.
            if "already exists" in str(e).lower():
                table = db.open_table(TABLE_NAME)
            else:
                raise

    return db, table


def _get_table_names(db) -> list[str]:
    """Handle LanceDB list_tables() return types across versions."""
    tables = db.list_tables()
    if isinstance(tables, list):
        return tables
    if hasattr(tables, "tables"):
        return list(getattr(tables, "tables") or [])
    return []


def get_existing_chunk_keys(table) -> set[str]:
    """Return set of `source::chunk_id` keys already in the table."""
    try:
        # LanceDB to_pandas() signature differs across versions; read then project.
        rows = table.to_pandas()
        if "source" not in rows.columns or "chunk_id" not in rows.columns:
            return set()
        return set(
            f"{src}::{chunk_id}"
            for src, chunk_id in zip(rows["source"], rows["chunk_id"])
            if isinstance(src, str) and isinstance(chunk_id, str)
        )
    except Exception:
        return set()


def _chunk_key(source: str, chunk_id: str) -> str:
    return f"{source}::{chunk_id}"


def _escape_sql_string(value: str) -> str:
    return value.replace("'", "''")


# ─────────────────────────────────────────────────────────────────────────────
# Main ingestion
# ─────────────────────────────────────────────────────────────────────────────

def ingest(
    source: Path,
    domain: str,
    db_path: Path = DEFAULT_DB_PATH,
    rebuild: bool = False,
    dry_run: bool = False,
    exclude: list[str] | None = None,
):
    source = source.expanduser().resolve()
    if not source.exists():
        print(f"ERROR: Source path does not exist: {source}")
        sys.exit(1)
    exclude_names = set(exclude or [])

    print(f"\n{'=' * 60}")
    print(f"Source : {source}")
    print(f"Domain : {domain}")
    print(f"DB     : {db_path}")
    print(f"Rebuild: {rebuild}")
    print(f"Dry run: {dry_run}")
    if exclude_names:
        print(f"Exclude: {sorted(exclude_names)}")
    print(f"{'=' * 60}\n")

    # Connect to DB
    if not dry_run:
        _, table = get_or_create_table(db_path)
    else:
        table = None

    # Collect files
    if source.is_file():
        if source.name in exclude_names:
            print(f"  [skip] {source} (excluded by --exclude)")
            files = []
        else:
            files = [source]
    else:
        if source.name in exclude_names:
            print(f"  [skip] {source} (excluded by --exclude)")
            files = []
        else:
            files = list(walk_files(source, exclude_names=exclude_names))

    print(f"Found {len(files)} file(s) to process.\n")

    rel_paths = [
        str(path.relative_to(source.parent) if source.is_dir() else path.name)
        for path in files
    ]

    if not dry_run and rebuild:
        print("Rebuild mode: deleting existing rows for selected sources...")
        for rel_path in rel_paths:
            try:
                table.delete(f"source = '{_escape_sql_string(rel_path)}'")
            except Exception as e:
                print(f"  [warn] Could not delete existing rows for {rel_path}: {e}")

    if not dry_run and not rebuild:
        existing_chunk_keys = get_existing_chunk_keys(table)
    else:
        existing_chunk_keys = set()

    all_records = []
    skipped_chunk_count = 0

    for path in files:
        rel_path = str(path.relative_to(source.parent) if source.is_dir() else path.name)

        print(f"  [read] {rel_path}")
        chunks = read_and_chunk(path)

        if not chunks:
            print(f"         → 0 chunks (skipped)")
            continue

        project = infer_project(path, source if source.is_dir() else source.parent)
        doc_type = infer_type(path)
        file_new_chunks = 0

        for chunk in chunks:
            chunk_key = _chunk_key(rel_path, chunk["chunk_id"])
            if not rebuild and chunk_key in existing_chunk_keys:
                skipped_chunk_count += 1
                continue
            all_records.append({
                "path": path,
                "rel_path": rel_path,
                "text": chunk["text"],
                "chunk_id": chunk["chunk_id"],
                "project": project,
                "domain": domain,
                "type": doc_type,
            })
            file_new_chunks += 1

        skipped_for_file = len(chunks) - file_new_chunks
        print(
            f"         → {file_new_chunks} new / {len(chunks)} total chunk(s), "
            f"project={project}, type={doc_type}, skipped={skipped_for_file}"
        )

    if not all_records:
        print("\nNothing new to index.")
        return

    print(f"\nEmbedding {len(all_records)} chunks...")

    if dry_run:
        print("[dry-run] Skipping embedding and DB write.")
        for r in all_records[:3]:
            print(f"  Sample: [{r['project']}] {r['rel_path']} / {r['chunk_id']}")
            print(f"    Text: {r['text'][:120]}...")
        return

    client = get_openai_client()
    indexed_count = 0

    for i in range(0, len(all_records), EMBED_BATCH_SIZE):
        batch_records = all_records[i:i + EMBED_BATCH_SIZE]
        batch_texts = [r["text"] for r in batch_records]
        vectors = embed_batch(client, batch_texts)
        if len(vectors) != len(batch_records):
            raise RuntimeError(
                f"Embedding count mismatch: got {len(vectors)} vectors for {len(batch_records)} inputs."
            )
        now = int(time.time() * 1000)
        rows = []

        for record, vector in zip(batch_records, vectors):
            rows.append({
                "id": str(uuid.uuid4()),
                "text": record["text"],
                "vector": vector,
                "source": record["rel_path"],
                "project": record["project"],
                "domain": record["domain"],
                "type": record["type"],
                "chunk_id": record["chunk_id"],
                "created_at": now,
            })

        # Checkpoint write: persist each embedded batch immediately.
        table.add(rows)
        indexed_count += len(rows)
        print(f"  [checkpoint] wrote batch {i // EMBED_BATCH_SIZE + 1}: {len(rows)} chunks (total={indexed_count})")

    print(f"\n✓ Indexed {indexed_count} chunks into '{TABLE_NAME}'.")
    if skipped_chunk_count:
        print(f"  Skipped already indexed chunks: {skipped_chunk_count}")
    print(f"  DB location: {db_path}")


# ─────────────────────────────────────────────────────────────────────────────
# Status command
# ─────────────────────────────────────────────────────────────────────────────

def show_status(db_path: Path):
    import lancedb

    db_path = db_path.expanduser()
    if not db_path.exists():
        print(f"Knowledge base not found at {db_path}")
        print("Run an ingestion first.")
        return

    db = lancedb.connect(str(db_path))
    if TABLE_NAME not in _get_table_names(db):
        print(f"Table '{TABLE_NAME}' does not exist yet.")
        return

    table = db.open_table(TABLE_NAME)
    df = table.to_pandas()
    total = len(df)

    print(f"\nKnowledge Base Status")
    print(f"  DB path : {db_path}")
    print(f"  Total   : {total} chunks\n")

    if total == 0:
        return

    print("  By domain:")
    for domain, group in df.groupby("domain"):
        print(f"    {domain}: {len(group)} chunks")

    print("\n  By project:")
    for project, group in df.groupby("project"):
        print(f"    {project}: {len(group)} chunks")

    print("\n  Sources indexed:")
    for source in sorted(df["source"].unique()):
        count = len(df[df["source"] == source])
        print(f"    {source}  ({count} chunks)")


# ─────────────────────────────────────────────────────────────────────────────
# CLI
# ─────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Ingest files into the OpenClaw local knowledge base.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Ingest SIR-SID project (recommended first run)
  python kb_ingest.py --source ~/Workplace/SIR-SID --domain research

  # Ingest SAV papers
  python kb_ingest.py --source "~/Documents/Study Materials/SAV Methods" --domain research

  # Ingest WettingDynamic code + notes
  python kb_ingest.py --source ~/Workplace/WettingDynamic --domain research

  # Ingest blog posts
  python kb_ingest.py --source ~/Documents/Blog/source/_posts --domain personal

  # Rebuild a source (re-embed and replace)
  python kb_ingest.py --source ~/Workplace/SIR-SID --domain research --rebuild

  # Dry run (preview without writing)
  python kb_ingest.py --source ~/Workplace/SIR-SID --domain research --dry-run

  # Show current KB status
  python kb_ingest.py --status
        """,
    )
    parser.add_argument("--source", type=Path, help="Source file or directory to ingest")
    parser.add_argument(
        "--domain",
        choices=["research", "projects", "personal"],
        help="Knowledge domain",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=DEFAULT_DB_PATH,
        help=f"LanceDB path (default: {DEFAULT_DB_PATH})",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Re-ingest files that are already indexed",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview chunking without embedding or writing",
    )
    parser.add_argument(
        "--status",
        action="store_true",
        help="Show KB status and exit",
    )
    parser.add_argument(
        "--exclude",
        nargs="*",
        default=[],
        help="One or more file/folder names to exclude from ingestion",
    )

    args = parser.parse_args()

    if args.status:
        show_status(args.db_path)
        return

    if not args.source or not args.domain:
        parser.print_help()
        print("\nERROR: --source and --domain are required (unless using --status).")
        sys.exit(1)

    ingest(
        source=args.source,
        domain=args.domain,
        db_path=args.db_path,
        rebuild=args.rebuild,
        dry_run=args.dry_run,
        exclude=args.exclude,
    )


if __name__ == "__main__":
    main()

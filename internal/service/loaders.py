"""文档加载器：把上传的文件解析成文字（LangChain 加载器 + 编码回退）。"""

import logging
from pathlib import Path

logger = logging.getLogger(__name__)

UPLOAD_DIR = Path(__file__).resolve().parents[2] / "storage" / "uploads"

# 允许上传的扩展名（与 load_file_to_text 支持的解析器保持一致）
ALLOWED_EXTENSIONS = {".pdf", ".csv", ".txt", ".md"}

# 单次上传大小默认上限（字节，管理员可在设置页通过 max_upload_mb 调整）
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
# 应用层硬上限（防止超大请求先打到业务逻辑；管理员可配的最大上传为 100MB）
HARD_UPLOAD_LIMIT_BYTES = 100 * 1024 * 1024


def load_file_to_text(path: str | Path) -> str:
    """根据文件扩展名选加载器，返回解析后的全文。"""
    path = Path(path)
    ext = path.suffix.lower()

    # PDF
    if ext == ".pdf":
        from langchain_community.document_loaders import PyPDFLoader
        return _docs_to_text(PyPDFLoader(str(path)).load())

    # CSV
    if ext == ".csv":
        from langchain_community.document_loaders import CSVLoader
        return _docs_to_text(CSVLoader(str(path)).load())

    # 文本类：优先 TextLoader（UTF-8），失败则按常见中文编码回退
    from langchain_community.document_loaders import TextLoader
    try:
        text = _docs_to_text(TextLoader(str(path), encoding="utf-8").load())
        if text.strip():
            return text
    except Exception:
        # 非 UTF-8 文件很常见，下面会按常见编码依次回退
        logger.debug("TextLoader 以 UTF-8 解析失败，尝试编码回退: %s", path, exc_info=True)

    data = path.read_bytes()
    for enc in ("utf-8-sig", "gbk", "big5", "latin-1"):
        try:
            return data.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="ignore")


def _docs_to_text(docs) -> str:
    """把 Document 列表拼成一段文字。"""
    return "\n\n".join(d.page_content for d in docs if d.page_content)

from fastapi import FastAPI, UploadFile, File, Form, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
import psycopg2
import os
import hashlib
import requests
import zipfile
import shutil
from bs4 import BeautifulSoup
from docx import Document
from pypdf import PdfReader

app = FastAPI(title="文本库系统")

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME", "textlib")
DB_USER = os.getenv("DB_USER", "textuser")
DB_PASSWORD = os.getenv("DB_PASSWORD", "Text@123")
UPLOAD_DIR = "uploads"
IMAGE_DIR = "uploads/images"

os.makedirs(UPLOAD_DIR, exist_ok=True)
os.makedirs(IMAGE_DIR, exist_ok=True)

templates = Jinja2Templates(directory="templates")


def get_conn():
    return psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        database=DB_NAME,
        user=DB_USER,
        password=DB_PASSWORD
    )


def init_db():
    conn = get_conn()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS texts (
            id VARCHAR(64) PRIMARY KEY,
            summary TEXT,
            content TEXT NOT NULL,
            keywords TEXT,
            source TEXT,
            image_paths TEXT
        )
    """)

    conn.commit()
    conn.close()


def generate_md5(summary: str, keywords: str) -> str:
    main_info = summary + keywords
    return hashlib.md5(main_info.encode("utf-8")).hexdigest()


def save_text(summary: str, content: str, keywords: str, source: str, image_paths: str = ""):
    text_id = generate_md5(summary, keywords)

    conn = get_conn()
    cursor = conn.cursor()

    cursor.execute(
        """
        INSERT INTO texts(id, summary, content, keywords, source, image_paths)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (text_id, summary, content, keywords, source, image_paths)
    )

    conn.commit()
    conn.close()

    return text_id

def extract_images_from_docx(docx_path: str, text_id: str):
    image_paths = []
    temp_dir = f"temp_{text_id}"

    with zipfile.ZipFile(docx_path, "r") as zip_ref:
        zip_ref.extractall(temp_dir)

    media_dir = os.path.join(temp_dir, "word", "media")

    if os.path.exists(media_dir):
        for filename in os.listdir(media_dir):
            old_path = os.path.join(media_dir, filename)
            new_filename = f"{text_id}_{filename}"
            new_path = os.path.join(IMAGE_DIR, new_filename)
            shutil.copy(old_path, new_path)
            image_paths.append(new_path)

    shutil.rmtree(temp_dir)

    return image_paths


def extract_text_from_file(file_path: str, filename: str) -> str:

    filename = filename.lower()

    if filename.endswith(".txt"):

        try:
            with open(file_path, "r", encoding="utf-8") as f:
                return f.read()

        except UnicodeDecodeError:
            with open(file_path, "r", encoding="gbk", errors="ignore") as f:
                return f.read()

    elif filename.endswith(".docx"):

        doc = Document(file_path)

        return "\n".join([para.text for para in doc.paragraphs])

    elif filename.endswith(".pdf"):

        reader = PdfReader(file_path)

        text = ""

        for page in reader.pages:
            text += page.extract_text() or ""
            text += "\n"

        return text

    else:
        raise ValueError("仅支持 txt、docx、pdf 文件")


class TextItem(BaseModel):
    summary: str
    content: str
    keywords: str
    source: str


init_db()


@app.get("/", response_class=HTMLResponse)
def index(request: Request):

    return templates.TemplateResponse(
        request=request,
        name="index.html"
    )


@app.post("/texts")
def add_text(item: TextItem):

    text_id = save_text(
        item.summary,
        item.content,
        item.keywords,
        item.source
    )

    return {
        "message": "手工输入文本已保存到文本库",
        "id": text_id
    }


@app.post("/upload")
async def upload_file(
    file: UploadFile = File(...),
    keywords: str = Form("")
):

    file_path = os.path.join(UPLOAD_DIR, file.filename)

    content_bytes = await file.read()

    with open(file_path, "wb") as f:
        f.write(content_bytes)

    try:
        content = extract_text_from_file(
            file_path,
            file.filename
        )

    except ValueError as e:
        return {"error": str(e)}

    lines = content.split("\n")

    summary = ""

    for line in lines:
        if line.strip():
            summary = line.strip()
            break

    text_id = generate_md5(summary, keywords)
    image_paths = []

    if file.filename.lower().endswith(".docx"):
        image_paths = extract_images_from_docx(file_path, text_id)

    image_paths_str = "\n".join(image_paths)

    text_id = save_text(
        summary,
        content,
        keywords,
        file_path,
        image_paths_str
    )

    return {
        "message": "文件已上传并保存到文本库",
        "id": text_id,
        "filename": file.filename
    }


@app.post("/crawl")
def crawl_url(url: str, keywords: str = ""):

    response = requests.get(url, timeout=10)

    response.encoding = response.apparent_encoding

    soup = BeautifulSoup(
        response.text,
        "html.parser"
    )

    text = soup.get_text(separator="\n")

    text = "\n".join(
        line.strip()
        for line in text.splitlines()
        if line.strip()
    )

    summary = text[:100]

    text_id = save_text(
        summary,
        text,
        keywords,
        url
    )

    return {
        "message": "网页内容已爬取并保存",
        "id": text_id,
        "source": url
    }


@app.get("/texts")
def list_texts():

    conn = get_conn()

    cursor = conn.cursor()

    cursor.execute(
    "SELECT id, summary, content, keywords, source, image_paths FROM texts"
)

    rows = cursor.fetchall()

    conn.close()

    return [
        {
            "id": row[0],
            "summary": row[1],
            "content": row[2],
            "keywords": row[3],
            "source": row[4],
            "image_paths": row[5]
        }

        for row in rows
    ]


@app.get("/search")
def search_text(keyword: str):

    conn = get_conn()

    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT id, summary, content, keywords, source, image_paths
FROM texts
        WHERE summary LIKE %s
        OR content LIKE %s
        OR keywords LIKE %s
        OR source LIKE %s
        """,
        (
            f"%{keyword}%",
            f"%{keyword}%",
            f"%{keyword}%",
            f"%{keyword}%"
        )
    )

    rows = cursor.fetchall()

    conn.close()

    return [
        {
            "id": row[0],
            "summary": row[1],
            "content": row[2],
            "keywords": row[3],
            "source": row[4],
            "image_paths": row[5]
        }

        for row in rows
    ]


@app.delete("/delete/{text_id}")
def delete_text(text_id: str):
    conn = get_conn()
    cursor = conn.cursor()

    cursor.execute(
    "DELETE FROM texts WHERE id=%s",
    (text_id,)
)
    conn.commit()
    conn.close()

    return {
        "message": "删除成功",
        "id": text_id
    }
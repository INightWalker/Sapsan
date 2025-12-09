import io
import os
import uuid
import sqlite3
from threading import Thread

from docx import Document
from fastapi import FastAPI, UploadFile, HTTPException
from langchain_openai import ChatOpenAI
from langchain.prompts import ChatPromptTemplate

app = FastAPI()

DB_PATH = os.getenv("DB_PATH", "/data/db.sqlite")


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = get_db()
    conn.execute("""
        CREATE TABLE IF NOT EXISTS documents (
            id TEXT PRIMARY KEY,
            text TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS questions (
            id TEXT PRIMARY KEY,
            file_id TEXT,
            question TEXT,
            status TEXT,
            answer TEXT
        )
    """)
    conn.commit()
    conn.close()


init_db()


def get_text_from_docx(content: bytes) -> str:
    doc = Document(io.BytesIO(content))
    return "\n".join(p.text for p in doc.paragraphs if p.text.strip())


def ask_llm(question_id: str, doc_text: str, question_text: str):
    try:
        llm = ChatOpenAI(model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"), temperature=0)
        
        prompt = ChatPromptTemplate.from_messages([
            ("system", "Отвечай на вопросы строго по документу. Если ответа нет в документе — скажи об этом."),
            ("human", "Документ:\n{document}\n\nВопрос: {question}")
        ])
        
        chain = prompt | llm
        result = chain.invoke({"document": doc_text, "question": question_text})
        
        conn = get_db()
        conn.execute("UPDATE questions SET status = ?, answer = ? WHERE id = ?",
                     ("completed", result.content, question_id))
        conn.commit()
        conn.close()
    except Exception as e:
        conn = get_db()
        conn.execute("UPDATE questions SET status = ?, answer = ? WHERE id = ?",
                     ("error", str(e), question_id))
        conn.commit()
        conn.close()


@app.post("/upload")
async def upload(file: UploadFile):
    if not file.filename.endswith(".docx"):
        raise HTTPException(400, "Нужен .docx файл")
    
    content = await file.read()
    text = get_text_from_docx(content)
    
    if not text:
        raise HTTPException(400, "Документ пустой")
    
    file_id = str(uuid.uuid4())
    
    conn = get_db()
    conn.execute("INSERT INTO documents (id, text) VALUES (?, ?)", (file_id, text))
    conn.commit()
    conn.close()
    
    return {"file_id": file_id}


@app.post("/question")
async def question(file_id: str, question: str):
    conn = get_db()
    row = conn.execute("SELECT text FROM documents WHERE id = ?", (file_id,)).fetchone()
    
    if not row:
        conn.close()
        raise HTTPException(404, "Файл не найден")
    
    doc_text = row["text"]
    question_id = str(uuid.uuid4())
    
    conn.execute("INSERT INTO questions (id, file_id, question, status, answer) VALUES (?, ?, ?, ?, ?)",
                 (question_id, file_id, question, "processing", None))
    conn.commit()
    conn.close()
    
    Thread(target=ask_llm, args=(question_id, doc_text, question)).start()
    
    return {"question_id": question_id}


@app.get("/answer/{question_id}")
async def answer(question_id: str):
    conn = get_db()
    row = conn.execute("SELECT status, answer FROM questions WHERE id = ?", (question_id,)).fetchone()
    conn.close()
    
    if not row:
        raise HTTPException(404, "Вопрос не найден")
    
    return {"status": row["status"], "answer": row["answer"]}

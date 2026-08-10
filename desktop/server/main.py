"""
Mobile Controller - Desktop Server Main Application Module.

This FastAPI application acts as the backend server on the desktop machine,
handling authentication, file tree & content retrieval, AI generation requests (via WebSocket),
terminal streaming (via WebSocket), device push notification registration, and git commit/revert actions.
"""

import os
import pathlib
from typing import Dict, Any, Optional

from dotenv import load_dotenv
load_dotenv()

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect, Depends, Header
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import logging
import json
import firebase_admin
from firebase_admin import credentials

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')

from ai_providers import generate, list_all_models, commit_changes, revert_file_changes
from terminal_ws import terminal_websocket

app = FastAPI(title="Mobile Controller - Desktop Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

PROJECT_ROOT = pathlib.Path(os.environ.get("MC_PROJECT_ROOT", ".")).resolve()
API_TOKEN = os.environ.get("MC_API_TOKEN", "default_secret_token_change_me")

firebase_app = None
try:
    firebase_key_path = os.environ.get("MC_FIREBASE_KEY_PATH")
    if firebase_key_path:
        key_file = (PROJECT_ROOT / firebase_key_path).resolve()
        if key_file.exists():
            cred = credentials.Certificate(str(key_file))
            firebase_app = firebase_admin.initialize_app(cred)
            logging.info("Firebase Admin SDK initialized successfully.")
        else:
            logging.warning(f"Firebase key file not found at {key_file}. Push notifications are disabled.")
    else:
        logging.warning("MC_FIREBASE_KEY_PATH not set. Push notifications are disabled.")
except Exception as e:
    logging.error(f"Failed to initialize Firebase Admin SDK: {e}. Push notifications are disabled.")

def verify_token(x_api_token: str = Header(None), token: str = Query(None)):
    req_token = x_api_token or token
    if req_token != API_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid API Token")

EXCLUDED_DIRS = {
    'venv', '.venv', '.git', '__pycache__', 'node_modules',
    '.dart_tool', 'build', '.gradle', '.idea', '.vs', '.vscode',
    'env', '.mypy_cache', '.pytest_cache', '.tox', 'dist', 'egg-info',
}

def is_blocked_path(path: pathlib.Path) -> bool:
    name = path.name.lower()
    if name.startswith(".env"):
        return True
    if name.endswith(".key") or name.endswith(".pem"):
        return True
    if name == "firebase-service-account.json":
        return True
    if "credentials" in name or "secrets" in name:
        return True
    if ".git" in path.parts:
        return True
    return False

def _build_tree(root: pathlib.Path) -> dict:
    def walk(directory: pathlib.Path) -> list:
        items = []
        try:
            entries = sorted(directory.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        except PermissionError:
            return items
        for entry in entries:
            if entry.name in EXCLUDED_DIRS:
                continue
            if is_blocked_path(entry):
                continue
            if entry.is_dir():
                children = walk(entry)
                if children: 
                    items.append({"name": entry.name, "type": "dir", "children": children})
            elif entry.is_file():
                items.append({"name": entry.name, "type": "file", "path": str(entry.relative_to(root))})
        return items

    return {"name": root.name, "type": "dir", "children": walk(root)}

def safe_path(user_path: str) -> pathlib.Path:
    candidate = (PROJECT_ROOT / user_path).resolve()
    if PROJECT_ROOT not in candidate.parents and candidate != PROJECT_ROOT:
        raise HTTPException(status_code=400, detail="Path is outside project root")
    if is_blocked_path(candidate):
        raise HTTPException(status_code=403, detail="Access to this file is forbidden (security policy).")
    return candidate

class PromptRequest(BaseModel):
    path: str
    prompt: str
    provider: Optional[str] = None
    model: Optional[str] = None

class WriteRequest(BaseModel):
    path: str
    new_content: str

class DeviceTokenRequest(BaseModel):
    token: str

class FileActionRequest(BaseModel):
    path: str

@app.post("/register-device")
def register_device(req: DeviceTokenRequest, token: str = Depends(verify_token)):
    token_file = pathlib.Path(__file__).parent / "device_token.json"
    try:
        with open(token_file, "w") as f:
            json.dump({"device_token": req.token}, f)
        return {"status": "success"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/health")
def health(token: str = Depends(verify_token)):
    return {"status": "ok", "project_root": str(PROJECT_ROOT)}

@app.get("/files")
def list_files(token: str = Depends(verify_token)):
    tree = _build_tree(PROJECT_ROOT)
    flat = []
    def flatten(node):
        if node["type"] == "file":
            flat.append(node["path"])
        else:
            for child in node.get("children", []):
                flatten(child)
    flatten(tree)
    return {"root": str(PROJECT_ROOT), "tree": tree, "files": sorted(flat)}

@app.get("/file")
def read_file(path: str = Query(...), token: str = Depends(verify_token)):
    file_path = safe_path(path)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    try:
        content = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="File is not text-readable")
    return {"path": path, "content": content}

@app.get("/file-diff")
async def get_file_diff(path: str = Query(...), token: str = Depends(verify_token)):
    file_path = safe_path(path)
    import subprocess
    import asyncio
    diff_res = await asyncio.to_thread(
        subprocess.run,
        ["git", "diff", "HEAD", "--", str(file_path)],
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace"
    )
    return {"path": path, "diff": diff_res.stdout}

@app.get("/models")
async def get_models(token: str = Depends(verify_token)):
    include_gemini = bool(os.getenv("GEMINI_API_KEY"))
    models = await list_all_models(include_gemini)
    return {"models": models}

@app.websocket("/ws/prompt")
async def websocket_prompt(websocket: WebSocket, token: str = Query(None)):
    if token != API_TOKEN:
        await websocket.close(code=1008, reason="Invalid API Token")
        return
    
    await websocket.accept()
    logging.info(f"WebSocket connection accepted for token: {token}")
    try:
        data = await websocket.receive_json()
        logging.info(f"Received JSON payload: {data}")
        path = data.get("path")
        prompt_text = data.get("prompt")
        provider = data.get("provider", "gemini")
        model = data.get("model", "gemini-1.5-pro")
        
        if not path or not prompt_text:
            await websocket.send_json({"error": "path and prompt required"})
            return
            
        full_path = safe_path(path)
        
        logging.info(f"Calling generate() for provider={provider}, model={model}, path={full_path}")
        result = await generate(provider, model, prompt_text, str(PROJECT_ROOT), str(full_path))
        logging.info(f"generate() returned successfully. Keys: {list(result.keys())}")
        
        if "explanation" not in result:
            await websocket.send_json({"error": "AI provider failed to return expected format"})
            return
            
        response_data = {
            "path": path,
            "original_content": "",
            "ai_response": result["explanation"],
            "new_content": result.get("new_content", ""),
            "diff": result.get("diff", "")
        }
        
        logging.info("Sending response back to client...")
        await websocket.send_json(response_data)
        logging.info("Response sent successfully.")
        
    except HTTPException as e:
        logging.warning(f"HTTPException in /ws/prompt: {e.detail}")
        await websocket.send_json({"error": e.detail})
    except WebSocketDisconnect:
        logging.info("Client disconnected.")
    except Exception as e:
        logging.exception("Unhandled exception in /ws/prompt flow!")
        await websocket.send_json({"error": str(e)})

@app.post("/write")
def write_file(req: WriteRequest, token: str = Depends(verify_token)):
    file_path = safe_path(req.path)
    file_path.write_text(req.new_content, encoding="utf-8")
    return {"status": "success", "path": req.path}

@app.post("/commit")
async def commit_endpoint(req: FileActionRequest, token: str = Depends(verify_token)):
    file_path = safe_path(req.path)
    await commit_changes(str(PROJECT_ROOT), str(file_path))
    return {"status": "success"}

@app.post("/revert")
async def revert_endpoint(req: FileActionRequest, token: str = Depends(verify_token)):
    file_path = safe_path(req.path)
    await revert_file_changes(str(PROJECT_ROOT), str(file_path))
    return {"status": "success"}

@app.websocket("/ws/terminal")
async def terminal_ws_endpoint(websocket: WebSocket, token: str):
    await terminal_websocket(websocket, token, API_TOKEN)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

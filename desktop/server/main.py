# Mobile Controller - Desktop Server
# FastAPI entry point handling file operations, AI prompts, push notifications, and terminal WebSockets.

import os
import pathlib
import re
import secrets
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


class _RedactTokenFilter(logging.Filter):
    """Masks token=... in log lines. uvicorn logs full request URLs, and the
    app passes the API token in WebSocket query strings."""

    _pattern = re.compile(r"(token=)[^&\s\"']+", re.IGNORECASE)

    def _redact(self, value):
        return self._pattern.sub(r"\1***", value) if isinstance(value, str) else value

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self._redact(record.msg)
        # Redact args in place: uvicorn's access formatter unpacks them.
        if isinstance(record.args, tuple):
            record.args = tuple(self._redact(a) for a in record.args)
        return True


for _name in ("uvicorn.access", "uvicorn.error"):
    logging.getLogger(_name).addFilter(_RedactTokenFilter())

from ai_providers import generate, list_all_models, commit_changes, revert_file_changes
from terminal_ws import terminal_websocket

app = FastAPI(title="Mobile Controller - Desktop Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

class AppState:
    PROJECT_ROOT = pathlib.Path(os.environ.get("MC_PROJECT_ROOT", ".")).resolve()

state = AppState()
API_TOKEN = os.environ.get("MC_API_TOKEN", "").strip()
if not API_TOKEN or API_TOKEN == "default_secret_token_change_me":
    raise RuntimeError(
        "Set MC_API_TOKEN in desktop/server/.env to a long random value. "
        "The server will not start with a missing or published default token."
    )

def token_ok(candidate: Optional[str]) -> bool:
    """Constant-time comparison against API_TOKEN."""
    return isinstance(candidate, str) and secrets.compare_digest(
        candidate.encode("utf-8"), API_TOKEN.encode("utf-8")
    )

firebase_app = None
FIREBASE_KEY_FILE: Optional[pathlib.Path] = None
try:
    firebase_key_path = os.environ.get("MC_FIREBASE_KEY_PATH")
    if firebase_key_path:
        key_file = (state.PROJECT_ROOT / firebase_key_path).resolve()
        FIREBASE_KEY_FILE = key_file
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
    if not token_ok(x_api_token or token):
        raise HTTPException(status_code=401, detail="Invalid API Token")

EXCLUDED_DIRS = {
    'venv', '.venv', '.git', '__pycache__', 'node_modules',
    '.dart_tool', 'build', '.gradle', '.idea', '.vs', '.vscode',
    'env', '.mypy_cache', '.pytest_cache', '.tox', 'dist', 'egg-info',
}

def is_blocked_path(path: pathlib.Path) -> bool:
    name = path.name.lower()
    # The configured key file, whatever it is named. Compare names first so
    # the tree walk does not resolve() every file.
    if FIREBASE_KEY_FILE is not None and name == FIREBASE_KEY_FILE.name.lower():
        try:
            if path.resolve() == FIREBASE_KEY_FILE:
                return True
        except OSError:
            pass
    # Firebase's default download name: <project>-firebase-adminsdk-xxxxx.json
    if "firebase-adminsdk" in name or "service-account" in name or "serviceaccount" in name:
        return True
    if name.startswith(".env"):
        return True
    if name.endswith(".key") or name.endswith(".pem"):
        return True
    if name in {
        "firebase-service-account.json",
        "google-services.json",
        "firebase_options.dart",
        "device_token.json",
        "api_keys.json",
    }:
        return True
    if name.endswith(".log") or name.endswith(".iml"):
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
    candidate = (state.PROJECT_ROOT / user_path).resolve()
    if state.PROJECT_ROOT not in candidate.parents and candidate != state.PROJECT_ROOT:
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

class ProjectRequest(BaseModel):
    path: str

class CreateFolderRequest(BaseModel):
    parent_path: str
    folder_name: str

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
    return {"status": "ok", "project_root": str(state.PROJECT_ROOT)}

@app.get("/files")
def list_files(token: str = Depends(verify_token)):
    tree = _build_tree(state.PROJECT_ROOT)
    flat = []
    def flatten(node):
        if node["type"] == "file":
            flat.append(node["path"])
        else:
            for child in node.get("children", []):
                flatten(child)
    flatten(tree)
    return {"root": str(state.PROJECT_ROOT), "tree": tree, "files": sorted(flat)}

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
        cwd=str(state.PROJECT_ROOT),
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
    if not token_ok(token):
        await websocket.close(code=1008, reason="Invalid API Token")
        return
    
    await websocket.accept()
    logging.info("WebSocket prompt connection accepted")
    try:
        data = await websocket.receive_json()
        logging.info(
            "Prompt request path=%s provider=%s model=%s",
            data.get("path"),
            data.get("provider", "gemini"),
            data.get("model") or "(default)",
        )
        path = data.get("path")
        prompt_text = data.get("prompt")
        provider = data.get("provider", "gemini")
        model = data.get("model") or ""  # empty = provider's default model
        
        if not path or not prompt_text:
            await websocket.send_json({"error": "path and prompt required"})
            return
            
        full_path = safe_path(path)
        
        logging.info(f"Calling generate() for provider={provider}, model={model}, path={full_path}")
        result = await generate(provider, model, prompt_text, str(state.PROJECT_ROOT), str(full_path))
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
    await commit_changes(str(state.PROJECT_ROOT), str(file_path))
    return {"status": "success"}

@app.post("/revert")
async def revert_endpoint(req: FileActionRequest, token: str = Depends(verify_token)):
    file_path = safe_path(req.path)
    await revert_file_changes(str(state.PROJECT_ROOT), str(file_path))
    return {"status": "success"}

@app.get("/project")
def get_project(token: str = Depends(verify_token)):
    return {"project_root": str(state.PROJECT_ROOT)}

def _allowed_roots() -> list:
    """Folders the phone may browse, create folders in, and pick as a project:
    each MC_ALLOWED_ROOTS entry (separated by os.pathsep, ';' on Windows),
    then the home folder. Never the whole disk."""
    roots = []
    for entry in os.environ.get("MC_ALLOWED_ROOTS", "").split(os.pathsep):
        if entry.strip():
            roots.append(pathlib.Path(entry.strip()).expanduser().resolve())
    roots.append(pathlib.Path(os.path.expanduser("~")).resolve())
    return roots

ALLOWED_ROOTS = _allowed_roots()
INITIAL_PROJECT_ROOT = state.PROJECT_ROOT

def require_allowed(path: pathlib.Path) -> None:
    if path == INITIAL_PROJECT_ROOT:
        return  # always allow switching back to the configured project
    for root in ALLOWED_ROOTS:
        if path == root or root in path.parents:
            return
    raise HTTPException(
        status_code=403,
        detail="Outside allowed folders (home folder or MC_ALLOWED_ROOTS)",
    )

@app.post("/project")
def set_project(req: ProjectRequest, token: str = Depends(verify_token)):
    new_path = pathlib.Path(req.path).resolve()
    # Same boundary as /browse-folders, so the phone can never make e.g.
    # C:\ or / the project and then read or write files there.
    require_allowed(new_path)
    if not new_path.exists() or not new_path.is_dir():
        raise HTTPException(status_code=400, detail="Invalid project path")
    state.PROJECT_ROOT = new_path
    return {"project_root": str(state.PROJECT_ROOT)}

@app.get("/browse-folders")
def browse_folders(path: str = Query(None), token: str = Depends(verify_token)):
    target_path = pathlib.Path(path).resolve() if path else ALLOWED_ROOTS[0]
    require_allowed(target_path)
    if not target_path.exists() or not target_path.is_dir():
        raise HTTPException(status_code=400, detail="Invalid path")
    
    folders = []
    try:
        for entry in target_path.iterdir():
            if entry.is_dir() and entry.name not in EXCLUDED_DIRS and not is_blocked_path(entry):
                folders.append({"name": entry.name, "path": str(entry.resolve())})
    except PermissionError:
        pass
    
    return {"current_path": str(target_path), "folders": sorted(folders, key=lambda f: f["name"].lower())}

@app.post("/create-folder")
def create_folder(req: CreateFolderRequest, token: str = Depends(verify_token)):
    parent_path = pathlib.Path(req.parent_path).resolve()
    require_allowed(parent_path)

    if "/" in req.folder_name or "\\" in req.folder_name or ".." in req.folder_name:
        raise HTTPException(status_code=400, detail="Invalid folder name")
        
    new_folder = parent_path / req.folder_name
    try:
        new_folder.mkdir(parents=True, exist_ok=False)
        return {"status": "success", "path": str(new_folder.resolve())}
    except FileExistsError:
        raise HTTPException(status_code=400, detail="Folder already exists")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.websocket("/ws/terminal")
async def terminal_ws_endpoint(websocket: WebSocket, token: str = Query(None)):
    if not token_ok(token):
        # Reject before accepting, so no shell is ever started.
        await websocket.close(code=1008, reason="Invalid API Token")
        return
    await terminal_websocket(websocket, str(state.PROJECT_ROOT))

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)

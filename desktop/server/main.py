"""
Mobile Controller - Desktop Server (Phase 0 / Phase 1 / Phase 2)

Run this on your laptop. Your phone (over Tailscale) talks to this server.

Endpoints in this file:
  GET  /health          -> confirm the server is alive
  GET  /file?path=...   -> read a file's content (Phase 1)
  POST /prompt          -> send a prompt + file content to an LLM (Phase 2)

Nothing here writes files yet, and there's no auth yet.
That's intentional - Phase 1/2 is about proving the pipe works.
Do NOT expose this over the open internet without Phase 5 (auth) done.
Tailscale keeps this private to your own devices in the meantime.
"""

import os
import pathlib

from dotenv import load_dotenv
load_dotenv()  # loads .env file from current directory

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect, Depends, Header
from fastapi.middleware.cors import CORSMiddleware
from typing import Dict, Any, Optional

# Phase 6 imports
from ai_providers import generate, list_all_models, commit_changes, revert_all_changes
from terminal_ws import terminal_websocket

from pydantic import BaseModel

app = FastAPI(title="Mobile Controller - Desktop Server")

# Allow the Flutter app to call this from anywhere (fine for local/Tailscale use).
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Config - change this to the project folder you want to control from your phone
# ---------------------------------------------------------------------------
PROJECT_ROOT = pathlib.Path(os.environ.get("MC_PROJECT_ROOT", ".")).resolve()
API_TOKEN = os.environ.get("MC_API_TOKEN", "default_secret_token_change_me")

def verify_token(x_api_token: str = Header(None), token: str = Query(None)):
    req_token = x_api_token or token
    if req_token != API_TOKEN:
        raise HTTPException(status_code=401, detail="Invalid API Token")



# Directories to exclude from file listings
EXCLUDED_DIRS = {
    'venv', '.venv', '.git', '__pycache__', 'node_modules',
    '.dart_tool', 'build', '.gradle', '.idea', '.vs', '.vscode',
    'env', '.mypy_cache', '.pytest_cache', '.tox', 'dist', 'egg-info',
}


def _build_tree(root: pathlib.Path) -> dict:
    """Build a nested folder/file tree, skipping excluded directories."""
    def walk(directory: pathlib.Path) -> list:
        items = []
        try:
            entries = sorted(directory.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        except PermissionError:
            return items
        for entry in entries:
            if entry.name in EXCLUDED_DIRS:
                continue
            if entry.is_dir():
                children = walk(entry)
                if children:  # only include non-empty dirs
                    items.append({
                        "name": entry.name,
                        "type": "dir",
                        "children": children,
                    })
            elif entry.is_file():
                items.append({
                    "name": entry.name,
                    "type": "file",
                    "path": str(entry.relative_to(root)),
                })
        return items

    return {
        "name": root.name,
        "type": "dir",
        "children": walk(root),
    }

def safe_path(user_path: str) -> pathlib.Path:
    """
    Resolve a path the phone sent us, and make sure it's actually inside
    PROJECT_ROOT. This stops a request like path=../../../etc/passwd
    from reading files outside your project. Basic, but necessary from day 1.
    """
    candidate = (PROJECT_ROOT / user_path).resolve()
    if PROJECT_ROOT not in candidate.parents and candidate != PROJECT_ROOT:
        raise HTTPException(status_code=400, detail="Path is outside project root")
    return candidate

@app.get("/models")
async def get_models(token: str = Depends(verify_token)):
    include_gemini = bool(os.getenv("GEMINI_API_KEY"))
    models = await list_all_models(include_gemini)
    return {"models": models}

@app.post("/prompt")
async def process_prompt(req: PromptRequest, token: str = Depends(verify_token)):
    if not req.path or not req.prompt:
        raise HTTPException(status_code=400, detail="path and prompt required")
    
    full_path = safe_path(req.path)
    
    # We now expect provider and model to be passed from the client
    # Default to gemini if not provided for backward compatibility
    provider = req.provider if hasattr(req, 'provider') and req.provider else "gemini"
    model = req.model if hasattr(req, 'model') and req.model else "gemini-1.5-pro"
    
    result = await generate(provider, model, req.prompt, PROJECT_ROOT, full_path)
    
    if "explanation" not in result:
        raise HTTPException(status_code=500, detail="AI provider failed to return expected format")
        
    return result

@app.post("/commit")
async def commit_endpoint(token: str = Depends(verify_token)):
    await commit_changes(PROJECT_ROOT)
    return {"status": "success"}

@app.post("/revert")
async def revert_endpoint(token: str = Depends(verify_token)):
    await revert_all_changes(PROJECT_ROOT)
    return {"status": "success"}

@app.websocket("/ws/terminal")
async def terminal_ws_endpoint(websocket: WebSocket, token: str):
    await terminal_websocket(websocket, token, API_TOKEN)


@app.get("/health")
def health(token: str = Depends(verify_token)):
    return {"status": "ok", "project_root": str(PROJECT_ROOT)}


@app.get("/files")
def list_files(token: str = Depends(verify_token)):
    """Recursive file listing with tree structure and exclusions."""
    tree = _build_tree(PROJECT_ROOT)
    # Also provide flat list for backward compat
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
def read_file(path: str = Query(..., description="Path relative to project root"), token: str = Depends(verify_token)):
    file_path = safe_path(path)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")
    try:
        content = file_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise HTTPException(status_code=400, detail="File is not text-readable")
    return {"path": path, "content": content}


# ---------------------------------------------------------------------------
# Phase 2: Prompt -> AI response
# ---------------------------------------------------------------------------
class PromptRequest(BaseModel):
    path: str
    prompt: str
    provider: Optional[str] = None
    model: Optional[str] = None


class PromptResponse(BaseModel):
    path: str
    original_content: str
    ai_response: str
    new_content: str = ""
    diff: str = ""


class WriteRequest(BaseModel):
    path: str
    new_content: str


def call_ai(prompt: str, file_content: str) -> dict:
    """
    Call Google Gemini to get a real AI response.
    Set GEMINI_API_KEY in your .env file.
    Falls back to a placeholder if no key is configured.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        return {
            "explanation": (
                "[AI response placeholder]\n"
                f"You asked: {prompt}\n"
                f"File is {len(file_content)} characters long.\n"
                "Set GEMINI_API_KEY in desktop/server/.env to get real AI responses."
            ),
            "new_content": file_content
        }

    try:
        from google import genai

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=f"Here is a file:\n\n{file_content}\n\nRequest: {prompt}\n\nReturn JSON with 'explanation' (string) and 'new_content' (string, the complete updated file) keys.",
            config={"response_mime_type": "application/json"}
        )
        import json
        try:
            return json.loads(response.text)
        except json.JSONDecodeError:
            return {
                "explanation": "Failed to parse AI response as JSON.\nRaw response:\n" + response.text,
                "new_content": file_content
            }
    except Exception as e:
        error_str = str(e)
        if "RESOURCE_EXHAUSTED" in error_str or "429" in error_str:
            return {
                "explanation": (
                    "[Rate limited] Gemini free tier quota exceeded.\n"
                    "This usually fixes itself in a minute. Try again shortly.\n"
                    "If it persists, create a new API key at aistudio.google.com/apikey"
                ),
                "new_content": file_content
            }
        return {
            "explanation": f"[AI error] {e}",
            "new_content": file_content
        }


@app.post("/prompt", response_model=PromptResponse)
def prompt(req: PromptRequest, token: str = Depends(verify_token)):
    file_path = safe_path(req.path)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    original_content = file_path.read_text(encoding="utf-8")
    ai_result = call_ai(req.prompt, original_content)
    
    explanation = ai_result.get("explanation", "No explanation provided.")
    new_content = ai_result.get("new_content", original_content)

    import difflib
    diff_lines = list(difflib.unified_diff(
        original_content.splitlines(keepends=True),
        new_content.splitlines(keepends=True),
        fromfile=req.path,
        tofile=req.path
    ))
    diff_text = "".join(diff_lines)

    return PromptResponse(
        path=req.path,
        original_content=original_content,
        ai_response=explanation,
        new_content=new_content,
        diff=diff_text,
    )


@app.websocket("/ws/prompt")
async def websocket_prompt(websocket: WebSocket, token: str = Query(None)):
    if token != API_TOKEN:
        await websocket.close(code=1008, reason="Invalid API Token")
        return
    await websocket.accept()
    print("✅ WebSocket connection opened for prompt!")
    try:
        data = await websocket.receive_json()
        path = data.get("path")
        prompt_text = data.get("prompt")
        
        if not path or not prompt_text:
            await websocket.send_json({"error": "Missing path or prompt"})
            return

        try:
            file_path = safe_path(path)
            if not file_path.is_file():
                await websocket.send_json({"error": "File not found"})
                return

            original_content = file_path.read_text(encoding="utf-8")
            
            # Run AI call in thread pool to not block
            import asyncio
            ai_result = await asyncio.to_thread(call_ai, prompt_text, original_content)
            
            explanation = ai_result.get("explanation", "No explanation provided.")
            new_content = ai_result.get("new_content", original_content)

            import difflib
            diff_lines = list(difflib.unified_diff(
                original_content.splitlines(keepends=True),
                new_content.splitlines(keepends=True),
                fromfile=path,
                tofile=path
            ))
            diff_text = "".join(diff_lines)

            response_data = PromptResponse(
                path=path,
                original_content=original_content,
                ai_response=explanation,
                new_content=new_content,
                diff=diff_text,
            ).model_dump()
            
            await websocket.send_json(response_data)
        except HTTPException as e:
            await websocket.send_json({"error": e.detail})
        except Exception as e:
            await websocket.send_json({"error": str(e)})

    except WebSocketDisconnect:
        pass


@app.post("/write")
def write_file(req: WriteRequest, token: str = Depends(verify_token)):
    file_path = safe_path(req.path)
    file_path.write_text(req.new_content, encoding="utf-8")
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn
    # 0.0.0.0 so your phone (over Tailscale or Wi-Fi) can actually reach it.
    uvicorn.run(app, host="0.0.0.0", port=8000)

import os
import json
import difflib
import subprocess
import asyncio
import logging
import urllib.request
from pathlib import Path
from typing import Dict, Any, List, Optional

# Used when the Gemini model list can't be fetched or no model was chosen.
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
OLLAMA_URL = os.environ.get("MC_OLLAMA_URL", "http://localhost:11434")
# Files larger than this are not sent to Gemini / Ollama.
MAX_FILE_CHARS = 200_000

# Model names containing these are not text-editing chat models.
_GEMINI_SKIP = ("tts", "image", "embedding", "live", "audio", "vision", "aqa", "robotics")
_gemini_models_cache: Optional[List[str]] = None


def _list_gemini_models_sync() -> List[str]:
    from google import genai
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    names = []
    for m in client.models.list():
        name = (m.name or "").removeprefix("models/")
        if "gemini" not in name or any(s in name for s in _GEMINI_SKIP):
            continue
        if "generateContent" not in (m.supported_actions or []):
            continue
        names.append(name)
    return sorted(names)


def _list_ollama_models_sync() -> List[str]:
    with urllib.request.urlopen(f"{OLLAMA_URL}/api/tags", timeout=1) as response:
        data = json.loads(response.read().decode())
    return [m["name"] for m in data.get("models", []) if m.get("name")]


async def list_all_models(include_gemini: bool) -> list:
    global _gemini_models_cache
    models = [{"provider": "agy", "name": "agy"}]

    if include_gemini:
        if _gemini_models_cache is None:
            try:
                _gemini_models_cache = await asyncio.to_thread(_list_gemini_models_sync) or [DEFAULT_GEMINI_MODEL]
            except Exception as e:
                logging.warning(f"Could not list Gemini models ({e}); offering {DEFAULT_GEMINI_MODEL}.")
                return models + [{"provider": "gemini", "name": DEFAULT_GEMINI_MODEL}] + await _ollama_entries()
        # Put the default first so it is what the app selects initially.
        names = sorted(_gemini_models_cache, key=lambda n: n != DEFAULT_GEMINI_MODEL)
        models += [{"provider": "gemini", "name": n} for n in names]

    return models + await _ollama_entries()


async def _ollama_entries() -> list:
    try:
        names = await asyncio.to_thread(_list_ollama_models_sync)
    except Exception:
        return []  # Ollama is not running or not installed
    return [{"provider": "ollama", "name": n} for n in names]


# ---------------------------------------------------------------------------
# Gemini / Ollama: return the edited file; nothing is written until the user
# taps Accept in the app (which calls POST /write).
# ---------------------------------------------------------------------------

def _build_edit_prompt(rel_path: str, content: str, request: str) -> str:
    return (
        f"You are editing the file `{rel_path}`.\n\n"
        f"Current content:\n<<<FILE\n{content}\nFILE>>>\n\n"
        f"Request: {request}\n\n"
        "Respond with a JSON object with exactly two keys:\n"
        '  "explanation": a short description of what you changed (or why you changed nothing),\n'
        '  "new_content": the COMPLETE updated file content (not a diff or excerpt).\n'
        "If no change is needed, return the original content unchanged in new_content."
    )


def _parse_edit_response(text: str) -> Dict[str, str]:
    text = text.strip()
    # Some models wrap JSON in a ```json fence despite being asked not to.
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    data = json.loads(text)
    if not isinstance(data, dict) or not isinstance(data.get("new_content"), str):
        raise ValueError("response JSON has no string 'new_content'")
    return {"explanation": str(data.get("explanation", "")), "new_content": data["new_content"]}


async def _call_gemini(model: str, prompt: str) -> str:
    from google import genai
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    # Time limit so a stalled request can't leave the phone waiting forever.
    response = await asyncio.wait_for(
        client.aio.models.generate_content(
            model=model,
            contents=prompt,
            config={"response_mime_type": "application/json"},
        ),
        timeout=300,
    )
    return response.text or ""


def _call_ollama_sync(model: str, prompt: str) -> str:
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "format": "json",
        "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat", data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=600) as response:
        data = json.loads(response.read().decode("utf-8"))
    return data.get("message", {}).get("content", "")


async def _edit_file_with_llm(provider: str, model: str, prompt: str, project_root: str, file_path: str) -> Dict[str, str]:
    path = Path(file_path)
    rel_path = os.path.relpath(path, project_root).replace(os.sep, "/")
    try:
        original = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        original = ""
    except UnicodeDecodeError:
        return {"explanation": f"{rel_path} is not a text file.", "diff": "", "new_content": ""}
    if len(original) > MAX_FILE_CHARS:
        return {
            "explanation": f"{rel_path} is too large to send ({len(original):,} characters, limit {MAX_FILE_CHARS:,}).",
            "diff": "", "new_content": "",
        }

    full_prompt = _build_edit_prompt(rel_path, original, prompt)
    try:
        if provider == "gemini":
            if not os.environ.get("GEMINI_API_KEY"):
                return {"explanation": "GEMINI_API_KEY is not set on the server.", "diff": "", "new_content": ""}
            text = await _call_gemini(model or DEFAULT_GEMINI_MODEL, full_prompt)
        else:
            if not model:
                return {"explanation": "No Ollama model selected.", "diff": "", "new_content": ""}
            text = await asyncio.to_thread(_call_ollama_sync, model, full_prompt)
    except Exception as e:
        logging.exception(f"{provider} request failed")
        return {"explanation": f"{provider} request failed: {e}", "diff": "", "new_content": ""}

    try:
        result = _parse_edit_response(text)
    except Exception as e:
        logging.warning(f"Could not parse {provider} response: {e}")
        return {
            "explanation": f"{provider} returned a response that could not be used ({e}).",
            "diff": "", "new_content": "",
        }

    new_content = result["new_content"]
    if new_content == original:
        return {"explanation": result["explanation"] or "No changes.", "diff": "", "new_content": ""}

    diff = "".join(difflib.unified_diff(
        original.splitlines(keepends=True),
        new_content.splitlines(keepends=True),
        fromfile=f"a/{rel_path}",
        tofile=f"b/{rel_path}",
    ))
    return {"explanation": result["explanation"], "diff": diff, "new_content": new_content}


async def generate(provider: str, model: str, prompt: str, project_root: str, file_path: str = None) -> Dict[str, str]:
    if provider == "agy":
        try:
            import shutil
            agy_cmd = shutil.which("agy")
            if not agy_cmd:
                # Fallback for Windows if not in PATH
                agy_cmd = os.path.join(os.environ.get("LOCALAPPDATA", ""), "agy", "bin", "agy.exe")
                if not os.path.exists(agy_cmd):
                    agy_cmd = "agy" # Will fail and be caught below

            # agy modifies files on disk.
            # Add target file to the prompt context so agy knows what to edit
            full_prompt = f"Target file: {file_path}\nUser prompt: {prompt}" if file_path else prompt
            
            # WARNING: This subprocess must be fully awaited (blocking) before proceeding.
            # If this is changed to a non-blocking call (e.g. Popen without communicate()),
            # the git diff command below will run prematurely and return empty results.
            # SECURITY NOTE: --dangerously-skip-permissions is combined with --sandbox.
            # --sandbox wraps shell commands in a Windows AppContainer (kernel-enforced
            # OS isolation) - agy can run shell commands without an approval prompt,
            # but those commands are physically unable to modify files outside a
            # sandboxed temp folder, touch protected system resources, or cause
            # destructive changes. This is NOT a plain unprotected skip-permissions
            # call - the protection comes from OS-level containment, not a UI prompt.
            res = await asyncio.to_thread(
                subprocess.run,
                [agy_cmd, "-p", full_prompt, "--output-format", "json", "--dangerously-skip-permissions", "--sandbox"],
                cwd=project_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace"
            )
            
            
            import datetime
            output = res.stderr + "\n" + res.stdout
            output = output.encode("ascii", "ignore").decode("ascii")
            
            debug_log_path = Path(project_root) / "agy_debug.log"
            timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            try:
                with open(debug_log_path, "a", encoding="utf-8") as f:
                    f.write(f"\n[{timestamp}] agy output for prompt: {prompt}\n")
                    f.write(output)
                    f.write("\n" + "-"*40 + "\n")
            except Exception:
                pass
                
            if res.returncode != 0:
                ret_val = {"explanation": f"agy error:\n{output}", "diff": ""}
                status = "error"
            elif "permission that headless mode cannot prompt for" in output:
                ret_val = {
                    "explanation": "⚠️ agy attempted an action that requires explicit permission (such as reading a file or running a shell command), but it was blocked because it's running in the background.\n\nSince you requested shell commands to require approval, agy cannot proceed headlessly. Try providing a more specific prompt or configure your permissions.",
                    "diff": ""
                }
                status = "blocked"
            else:
                # Grab the diff of what agy did (use HEAD to include staged changes)
                diff_res = await asyncio.to_thread(
                    subprocess.run,
                    ["git", "diff", "HEAD"],
                    cwd=project_root,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace"
                )
                ret_val = {"explanation": "agy completed modifications. Review the diff below.", "diff": diff_res.stdout, "new_content": ""}
                status = "success"

            try:
                import firebase_admin
                from firebase_admin import messaging
                device_token_path = Path(__file__).parent / "device_token.json"
                if device_token_path.exists():
                    with open(device_token_path, "r") as f:
                        data = json.load(f)
                        token = data.get("device_token")
                        if token:
                            trunc_prompt = prompt if len(prompt) <= 50 else prompt[:47] + "..."
                            trunc_prompt = trunc_prompt.encode("ascii", "ignore").decode("ascii")
                            message = messaging.Message(
                                notification=messaging.Notification(
                                    title="Agy Finished",
                                    body=f"[{status.upper()}] {trunc_prompt}",
                                ),
                                token=token,
                            )
                            logging.info(f"Attempting to send FCM notification to token: {token[:10]}...")
                            messaging.send(message)
                            logging.info("FCM notification sent successfully.")
                        else:
                            logging.warning("device_token.json exists but contains no valid device_token.")
                else:
                    logging.warning(f"No device_token.json found at {device_token_path}. Skipping FCM.")
            except Exception as e:
                logging.exception(f"Failed to send FCM notification: {e}")

            return ret_val
        except Exception as e:
            return {"explanation": f"Failed to run agy: {str(e)}", "diff": ""}
            
    elif provider in ("gemini", "ollama"):
        if not file_path:
            return {"explanation": "Select a file first.", "diff": "", "new_content": ""}
        return await _edit_file_with_llm(provider, model, prompt, project_root, file_path)

    return {"explanation": f"Unknown provider {provider}", "diff": ""}

async def commit_changes(project_root: str, path: str, message: str = "Applied AI changes"):
    await asyncio.to_thread(
        subprocess.run,
        ["git", "add", "--", path],
        cwd=project_root
    )
    await asyncio.to_thread(
        subprocess.run,
        ["git", "commit", "-m", message, "--", path],
        cwd=project_root
    )

async def revert_file_changes(project_root: str, path: str):
    await asyncio.to_thread(
        subprocess.run,
        ["git", "checkout", "--", path],
        cwd=project_root
    )

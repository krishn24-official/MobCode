import os
import json
import subprocess
import asyncio
import logging
from pathlib import Path
from typing import Dict, Any

async def list_all_models(include_gemini: bool) -> list:
    models = []
    # Agy model
    models.append({"provider": "agy", "name": "agy"})
    
    # Gemini
    if include_gemini:
        models.append({"provider": "gemini", "name": "gemini-1.5-pro"})
        
    # Ollama
    import urllib.request
    import json
    try:
        req = urllib.request.Request("http://localhost:11434/api/tags")
        with urllib.request.urlopen(req, timeout=1) as response:
            data = json.loads(response.read().decode())
            for m in data.get("models", []):
                models.append({"provider": "ollama", "name": m.get("name")})
    except Exception:
        pass # Ollama is not running or not installed
        
    return models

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
            
    elif provider == "gemini":
        # Placeholder for Gemini logic if needed in this file, or handle it via main.py as before
        return {"explanation": "Gemini integration via ai_providers is a stub.", "diff": ""}
        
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

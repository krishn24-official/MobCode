import os
import json
import subprocess
import asyncio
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
            res = await asyncio.to_thread(
                subprocess.run,
                [agy_cmd, "-p", full_prompt, "--output-format", "json", "--mode=accept-edits"],
                cwd=project_root,
                capture_output=True,
                text=True
            )
            
            
            import datetime
            output = res.stderr + "\n" + res.stdout
            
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
                return {"explanation": f"agy error:\n{output}", "diff": ""}
                
            if "permission that headless mode cannot prompt for" in output:
                return {
                    "explanation": "⚠️ agy attempted an action that requires explicit permission (such as reading a file or running a shell command), but it was blocked because it's running in the background.\n\nSince you requested shell commands to require approval, agy cannot proceed headlessly. Try providing a more specific prompt or configure your permissions.",
                    "diff": ""
                }
                
            # Grab the diff of what agy did (use HEAD to include staged changes)
            diff_res = await asyncio.to_thread(
                subprocess.run,
                ["git", "diff", "HEAD"],
                cwd=project_root,
                capture_output=True,
                text=True
            )
            
            return {"explanation": "agy completed modifications. Review the diff below.", "diff": diff_res.stdout, "new_content": ""}
        except Exception as e:
            return {"explanation": f"Failed to run agy: {str(e)}", "diff": ""}
            
    elif provider == "gemini":
        # Placeholder for Gemini logic if needed in this file, or handle it via main.py as before
        return {"explanation": "Gemini integration via ai_providers is a stub.", "diff": ""}
        
    return {"explanation": f"Unknown provider {provider}", "diff": ""}

async def commit_changes(project_root: str, message: str = "Applied AI changes"):
    await asyncio.to_thread(
        subprocess.run,
        ["git", "add", "-A"],
        cwd=project_root
    )
    await asyncio.to_thread(
        subprocess.run,
        ["git", "commit", "-m", message],
        cwd=project_root
    )

async def revert_all_changes(project_root: str):
    await asyncio.to_thread(
        subprocess.run,
        ["git", "checkout", "--", "."],
        cwd=project_root
    )
    await asyncio.to_thread(
        subprocess.run,
        ["git", "clean", "-fd"],
        cwd=project_root
    )

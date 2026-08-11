import asyncio
import os
import subprocess
from fastapi import WebSocket, WebSocketDisconnect

async def terminal_websocket(websocket: WebSocket, token: str, valid_token: str, project_root: str):
    await websocket.accept()
    if token != valid_token:
        await websocket.send_text("Invalid token\n")
        await websocket.close()
        return

    # Determine shell
    shell_cmd = "cmd.exe" if os.name == 'nt' else "bash"

    try:
        process = await asyncio.create_subprocess_exec(
            shell_cmd,
            cwd=project_root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT
        )
    except Exception as e:
        await websocket.send_text(f"Failed to start shell: {e}\n")
        await websocket.close()
        return

    async def read_stdout():
        try:
            while True:
                data = await process.stdout.read(1024)
                if not data:
                    break
                await websocket.send_text(data.decode('utf-8', errors='replace'))
        except Exception:
            pass

    async def write_stdin():
        try:
            while True:
                data = await websocket.receive_text()
                if process.stdin:
                    process.stdin.write(data.encode('utf-8'))
                    await process.stdin.drain()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass

    read_task = asyncio.create_task(read_stdout())
    write_task = asyncio.create_task(write_stdin())

    done, pending = await asyncio.wait(
        [read_task, write_task],
        return_when=asyncio.FIRST_COMPLETED
    )

    for task in pending:
        task.cancel()

    try:
        process.terminate()
    except Exception:
        pass

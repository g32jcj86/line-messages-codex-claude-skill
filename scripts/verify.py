"""檢查安裝結果；不讀取任何聊天內容。"""
import asyncio
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def tool_names():
    server = StdioServerParameters(command=sys.executable, args=["-X", "utf8", str(ROOT / "src/line_mcp_server.py")])
    async with stdio_client(server) as streams, ClientSession(*streams) as session:
        await session.initialize()
        return {tool.name for tool in (await session.list_tools()).tools}


assert asyncio.run(asyncio.wait_for(tool_names(), 60)) == {"line_archive_status", "line_search_archive", "line_read_archive"}
import av, webview  # noqa: E401,F401  影片與視窗元件要能載入
from local_ocr import create_engine
create_engine()
print("AI 查詢、視窗、影片與文字辨識元件都正常")

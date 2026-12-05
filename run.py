"""启动 Waitress（生产）：只监听回环地址，TLS 由 Nginx 终止。

    1 核 1G：threads=4；2G 以上可用 8。
"""

import bootstrap  # noqa: F401  # 本地 .deps/ 引导（可选）
import os

from waitress import serve

from app import create_app

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8000"))
    threads = int(os.environ.get("THREADS", "4"))
    app.logger.info("serving on http://%s:%s (threads=%s)", host, port, threads)
    serve(app, host=host, port=port, threads=threads)

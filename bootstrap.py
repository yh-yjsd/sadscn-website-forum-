"""可选的本地依赖引导。

仓库里若存在 `.deps/`（用 `pip install --target .deps -r requirements.txt` 装的离线依赖），
入口脚本会先把它加入 sys.path，这样 `python run.py` 在没装全局依赖的机器上也能直接跑。
正式部署按 requirements.txt 装进虚拟环境即可，这个文件不产生任何副作用。
"""

import os
import sys

_DEPS = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".deps")
if os.path.isdir(_DEPS) and _DEPS not in sys.path:
    sys.path.insert(0, _DEPS)

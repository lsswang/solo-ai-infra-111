"""确保测试在任意工作目录下都能导入 ``fishery`` 与本地的 ``tests.reference``。"""

import os
import sys

_ROOT = os.path.dirname(os.path.abspath(__file__))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

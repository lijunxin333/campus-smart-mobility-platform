# 文件用途：文件型 SQLite 测试环境
# 所属模块：工程验证
# 架构层次：测试配置
# 主要职责：基于项目配置指定独立且尚不存在的测试库文件，供并发与全量测试使用。

import os
from pathlib import Path

from config import settings as base_settings
from config.settings import *  # noqa: F403

# Django may replace its test database. Accept only a newly allocated path.
test_path = Path(os.environ["CAMPUS_TEST_DB"]).resolve()
if test_path.exists() or test_path == base_settings.DATABASES["default"]["NAME"]:
    raise ValueError("CAMPUS_TEST_DB must point to a new test database file.")

DATABASES = {"default": {**base_settings.DATABASES["default"], "TEST": {"NAME": test_path}}}

"""플랫폼 호환성 유틸리티."""

import os
import sys
import types


def ensure_windows_pwd_compat() -> None:
    """Windows 환경에서 Unix 전용 pwd 모듈 임포트 에러를 방지한다."""
    if sys.platform != "win32" or "pwd" in sys.modules:
        return

    class DummyPasswd:
        pw_name = os.getlogin() if hasattr(os, "getlogin") else "windows_user"
        pw_dir = os.path.expanduser("~")
        pw_uid = 0
        pw_gid = 0
        pw_gecos = "Windows User"
        pw_shell = ""

    pwd_module = types.ModuleType("pwd")
    pwd_module.getpwuid = lambda uid: DummyPasswd()
    pwd_module.getpwnam = lambda name: DummyPasswd()
    sys.modules["pwd"] = pwd_module

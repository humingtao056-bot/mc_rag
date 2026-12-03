"""
    配置管理模块：base/config.py

    读取顺序：环境变量 > config.ini > 代码内 fallback
    参考 edu_rag 的 base/config.py 结构，按 MC_RAG（Minecraft Wiki 抓取）的需要精简。
"""
import configparser
import os

# 项目根目录（base/ 的上一级）
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _as_bool(value, fallback=False):
    if value is None:
        return fallback
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _as_list(value, fallback=None):
    """支持 ini 里的逗号分隔写法，或 eval 风格的 ["a","b"]。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return list(fallback or [])
    if isinstance(value, (list, tuple)):
        return list(value)
    text = str(value).strip()
    if text.startswith("[") and text.endswith("]"):
        import ast
        return [str(x) for x in ast.literal_eval(text)]
    return [part.strip() for part in text.split(",") if part.strip()]


def _as_int_list(value, fallback=None):
    """逗号分隔的整数列表，如 allow_namespaces = 0,110。"""
    items = _as_list(value, fallback)
    result = []
    for item in items:
        try:
            result.append(int(str(item).strip()))
        except (TypeError, ValueError):
            continue
    return result if result else list(fallback or [])


class Config:
    def __init__(self, config_file=None):
        self.config = configparser.ConfigParser(interpolation=configparser.ExtendedInterpolation())
        self.PROJECT_ROOT = PROJECT_ROOT
        self.LOG_DIR = os.path.join(PROJECT_ROOT, "logs")
        self.DATA_DIR = os.path.join(PROJECT_ROOT, "data")
        self.OUTPUT_DIR = os.path.join(self.DATA_DIR, "output")
        self.RAW_DIR = os.path.join(self.DATA_DIR, "raw")
        self.LOG_FILE = os.path.join(self.LOG_DIR, "acquire.log")

        if config_file is None:
            config_file = os.path.join(PROJECT_ROOT, "config.ini")
        self.config.read(config_file, encoding="utf-8")

        # ---------------- 站点配置 ----------------
        self.BASE_URL = self._str("site", "base_url", "https://zh.minecraft.wiki").rstrip("/")
        self.LANG = self._str("site", "lang", "zh")
        # wiki 要求可识别的 UA，请把联系信息换成自己的
        self.USER_AGENT = self._str(
            "site", "user_agent",
            "MC-RAG/0.1 (educational RAG data acquisition; contact: local)",
        )
        self.REQUEST_DELAY = self._float("site", "request_delay", 1.0)
        self.TIMEOUT = self._float("site", "timeout", 30.0)
        self.RETRIES = self._int("site", "retries", 3)
        self.RESPECT_ROBOTS = self._bool("site", "respect_robots", True)

        # ---------------- 抓取范围 ----------------
        self.SEED_CATEGORIES = _as_list(self._str("acquire", "seed_categories", None),
                                        fallback=["方块", "物品", "生物", "机制", "教程"])
        self.MAX_DEPTH = self._int("acquire", "max_depth", 1)
        self.MAX_CATEGORIES = self._int("acquire", "max_categories", 80)
        self.MAX_PAGES = self._int("acquire", "max_pages", 300)
        self.MIN_CHAR = self._int("acquire", "min_char", 80)
        self.SAVE_RAW = self._bool("acquire", "save_raw", False)
        self.RESUME = self._bool("acquire", "resume", True)
        # 接受哪些命名空间：0 = 正文，9998 = Tutorial（该站自定义编号）
        self.ALLOW_NAMESPACES = _as_int_list(
            self._str("acquire", "allow_namespaces", None), fallback=[0, 9998]
        )

        # ---------------- 清洗规则 ----------------
        self.DROP_TAGS = _as_list(self._str("clean", "drop_tags", None))
        self.DROP_CLASSES = _as_list(self._str("clean", "drop_classes", None))
        self.DROP_IDS = _as_list(self._str("clean", "drop_ids", None))
        self.DROP_TABLE_CLASSES = _as_list(self._str("clean", "drop_table_classes", None))
        # 需要保留正文的命名空间外的前缀（Category:/File:/Draft: 等一律跳过）
        self.SKIP_TITLE_PREFIXES = _as_list(self._str("clean", "skip_title_prefixes", None))

    # ---------------- 取值小工具 ----------------
    def _raw(self, section, key):
        env_key = f"MC_RAG_{section.upper()}_{key.upper()}"
        if env_key in os.environ:
            return os.environ[env_key]
        if self.config.has_option(section, key):
            return self.config.get(section, key)
        return None

    def _str(self, section, key, fallback):
        value = self._raw(section, key)
        return value if value not in (None, "") else fallback

    def _int(self, section, key, fallback):
        value = self._raw(section, key)
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback

    def _float(self, section, key, fallback):
        value = self._raw(section, key)
        try:
            return float(value)
        except (TypeError, ValueError):
            return fallback

    def _bool(self, section, key, fallback):
        return _as_bool(self._raw(section, key), fallback)


config = Config()


if __name__ == "__main__":
    print("BASE_URL        =", config.BASE_URL)
    print("SEED_CATEGORIES =", config.SEED_CATEGORIES)
    print("MAX_PAGES       =", config.MAX_PAGES)
    print("DROP_CLASSES    =", config.DROP_CLASSES[:5], "...")

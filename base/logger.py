"""
    日志管理模块：base/logger.py
    参考 edu_rag 的 base/logger.py：控制台 DEBUG + 文件 INFO。
"""
import logging
import os

from base.config import config


def setup_logger(logger_name="MC_RAG", logger_file=config.LOG_FILE, console_level=logging.INFO):
    dirname = os.path.dirname(logger_file)
    if dirname and not os.path.exists(dirname):
        os.makedirs(dirname, exist_ok=True)

    logger = logging.getLogger(logger_name)
    logger.setLevel(logging.DEBUG)

    if not logger.handlers:
        formatter = logging.Formatter(
            "%(asctime)s - %(levelname)s - %(name)s - %(funcName)s - %(lineno)d - %(message)s"
        )

        stream_handler = logging.StreamHandler()
        stream_handler.setLevel(console_level)
        stream_handler.setFormatter(formatter)

        file_handler = logging.FileHandler(logger_file, mode="a", encoding="utf-8")
        file_handler.setLevel(logging.INFO)
        file_handler.setFormatter(formatter)

        logger.addHandler(stream_handler)
        logger.addHandler(file_handler)
        logger.propagate = False

    return logger


logger = setup_logger("MC_RAG")


if __name__ == "__main__":
    logger.debug("hello debug")
    logger.info("hello info")

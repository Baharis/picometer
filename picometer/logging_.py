from pathlib import Path
import logging
from typing import Any, Callable, Optional, TextIO, Union


formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')


def _get_logger() -> logging.Logger:
    """Set up logging, but don't log yet in case picometer is used as package"""
    logger_ = logging.getLogger('picometer')
    logger_.setLevel(logging.DEBUG)
    logger_.addHandler(logging.NullHandler())
    return logger_


logger = _get_logger()


def add_file_handler(path: Union[str, Path]) -> logging.FileHandler:
    """If used as program, allow logging directly to a file using `FileHandler`"""
    # now = datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    # path = str((p := Path(path)).with_suffix('')) + '_' + now + p.suffix
    file_handler = logging.FileHandler(path)
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)
    return file_handler


VERBOSITY_LEVELS: dict[int, tuple[int, int]] = {
    0: (logging.WARNING, logging.WARNING),
    1: (logging.INFO, logging.WARNING),
    2: (logging.DEBUG, logging.INFO),
    3: (logging.DEBUG, logging.DEBUG),
}


class TerminalFormatter(logging.Formatter):
    """Bare messages for terminal; prefix level if warning, name if external"""
    def format(self, record: logging.LogRecord) -> str:
        message = super().format(record)
        if not record.name.startswith('picometer'):
            message = f'({record.name}) {message}'
        if record.levelno >= logging.WARNING:
            message = f'{record.levelname}: {message}'
        return message


class VerbosityFilter(logging.Filter):
    """Pass records above separate thresholds for picometer and other libraries"""
    def __init__(self, picometer_level: int, other_level: int) -> None:
        super().__init__()
        self.picometer_level = picometer_level
        self.other_level = other_level

    def filter(self, record: logging.LogRecord) -> bool:
        is_picometer = record.name.startswith('picometer')
        level = self.picometer_level if is_picometer else self.other_level
        return record.levelno >= level


def add_stream_handler(
        verbosity: int = 0,
        stream: Optional[TextIO] = None,
) -> logging.StreamHandler:
    """
    If used as program, print log to `stream` (default: stderr) via root logger.
    Verbosity 0 prints warnings and errors only, 1 adds picometer INFO
    (progress), 2 adds picometer DEBUG and INFO of other libraries,
    3 or more prints DEBUG of all libraries.
    """
    picometer_level, other_level = VERBOSITY_LEVELS[min(max(verbosity, 0), 3)]
    stream_handler = logging.StreamHandler(stream)
    stream_handler.setLevel(logging.DEBUG)
    stream_handler.setFormatter(TerminalFormatter())
    stream_handler.addFilter(VerbosityFilter(picometer_level, other_level))
    root_logger = logging.getLogger()
    root_logger.setLevel(min(picometer_level, other_level))
    root_logger.addHandler(stream_handler)
    return stream_handler


class LogEventHandler(logging.Handler):
    """Custom handler for external log processing, see `register_log_listener`"""
    def __init__(self, log_callback) -> None:
        super().__init__()
        self.log_callback = log_callback  # A callback to process log events

    def emit(self, record) -> None:
        log_entry = self.format(record)
        self.log_callback(log_entry)  # Send log entry to the callback


def register_log_listener(log_callback: Callable[[str], Any]) -> LogEventHandler:
    """A simple implementation, register function to call it for each log entry"""
    log_event_handler = LogEventHandler(log_callback)
    log_event_handler.setLevel(logging.DEBUG)
    log_event_handler.setFormatter(formatter)
    logger.addHandler(log_event_handler)
    return log_event_handler

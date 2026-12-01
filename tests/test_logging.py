from contextlib import redirect_stderr
from io import StringIO
import logging
from pathlib import Path
import tempfile
import unittest

from picometer.logging_ import add_file_handler, add_stream_handler, register_log_listener
from picometer.instructions import Instruction, Routine
from picometer.process import process
from picometer.settings import SettingsError
from tests.test_instructions import get_yaml


class TestLogging(unittest.TestCase):

    def setUp(self) -> None:
        self.routine = Routine.from_string(get_yaml('test_ferrocene.yaml'))

    def test_file_handler(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            log_path = Path(temp_dir) / 'picometer.log'
            _ = add_file_handler(log_path)
            _ = process(self.routine)
            with open(log_path, 'r') as log_file:
                lines = log_file.readlines()
                self.assertGreater(len(lines), 1600)

    def test_log_listener(self) -> None:
        snatched_log_msg = []
        snatch_log_msg = lambda s: snatched_log_msg.append(s)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp_dir:
            log_path = Path(temp_dir) / 'picometer.log'
            _ = add_file_handler(log_path)
            register_log_listener(snatch_log_msg)
            _ = process(self.routine)
            with open(log_path, 'r') as log_file:
                self.assertEqual(snatched_log_msg, log_file.read().splitlines())


class TestStreamHandler(unittest.TestCase):

    def setUp(self) -> None:
        self.routine = Routine.from_string(get_yaml('test_ferrocene.yaml'))
        self.root_logger = logging.getLogger()
        self.root_level = self.root_logger.level
        self.stream = StringIO()

    def tearDown(self) -> None:
        for handler in self.root_logger.handlers[:]:
            if getattr(handler, 'stream', None) is self.stream:
                self.root_logger.removeHandler(handler)
        self.root_logger.setLevel(self.root_level)

    def test_library_use_is_silent(self) -> None:
        stderr = StringIO()
        with redirect_stderr(stderr):
            _ = process(self.routine)
        self.assertEqual(stderr.getvalue(), '')

    def test_default_hides_progress(self) -> None:
        add_stream_handler(verbosity=0, stream=self.stream)
        _ = process(self.routine)
        self.assertNotIn('[1/', self.stream.getvalue())

    def test_verbose_shows_progress(self) -> None:
        add_stream_handler(verbosity=1, stream=self.stream)
        _ = process(self.routine)
        output = self.stream.getvalue()
        self.assertIn(f'[1/{len(self.routine)}]', output)
        self.assertIn(f'[{len(self.routine)}/{len(self.routine)}]', output)
        self.assertNotIn('Initialized processor', output)

    def test_double_verbose_shows_debug(self) -> None:
        add_stream_handler(verbosity=2, stream=self.stream)
        _ = process(self.routine)
        self.assertIn('Initialized processor', self.stream.getvalue())

    def test_other_libraries_need_triple_verbose(self) -> None:
        other_logger = logging.getLogger('some_other_library')
        add_stream_handler(verbosity=2, stream=self.stream)
        other_logger.info('other info')
        other_logger.debug('other debug')
        self.assertIn('(some_other_library) other info', self.stream.getvalue())
        self.assertNotIn('other debug', self.stream.getvalue())
        self.tearDown()
        add_stream_handler(verbosity=3, stream=self.stream)
        other_logger.debug('other debug')
        self.assertIn('other debug', self.stream.getvalue())

    def test_load_no_match_warns(self) -> None:
        add_stream_handler(verbosity=0, stream=self.stream)
        routine = Routine([Instruction(load='no_such_file_*.cif')])
        _ = process(routine)
        self.assertIn('WARNING: No files match cif', self.stream.getvalue())

    def test_error_is_logged_before_raise(self) -> None:
        add_stream_handler(verbosity=0, stream=self.stream)
        routine = Routine([Instruction(set={'no_such_setting': True})])
        with self.assertRaises(SettingsError):
            _ = process(routine)
        self.assertIn('ERROR: Failed to process instruction [1/1]', self.stream.getvalue())

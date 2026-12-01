import logging
from typing import Callable, Dict, List

import pandas as pd

from picometer.atom import Locator
from picometer.models import ModelStates
from picometer.instructions import Instruction, Routine
from picometer.settings import Settings


logger = logging.getLogger(__name__)


class Processor:
    """
    This is the main class responsible for controlling, processing,
    storing current state, importing, exporting the current state
    of work performed in picometer via `process`ing `Instruction`s.
    """
    instructions: Dict[str, Callable] = {}

    def __init__(self, settings: Settings = None) -> None:
        self.evaluation_table = pd.DataFrame()
        self.history = Routine()
        self.model_states: ModelStates = ModelStates()
        self.selection: List[Locator] = []
        self.settings = Settings.from_yaml()
        if settings:
            self.settings.update(settings)
        logger.debug(f'Initialized processor {self}')

    def process(self, instruction: Instruction) -> None:
        """Process one instruction by handling it by dedicated `InstructionHandle`"""
        handler = instruction.handler(self)
        handler.handle(instruction)
        self.history.append(instruction)
        logger.debug(f'{self} processed {instruction}')


def process(routine: Routine) -> Processor:
    """Shorthand function to process a full `Routine` of `Instruction`s"""
    logger.debug(f'Bulk-processing {routine}')
    processor = Processor()
    n = len(routine)
    for i, instruction in enumerate(routine, start=1):
        logger.info(f'[{i}/{n}] {instruction.as_dict()}')
        try:
            processor.process(instruction)
        except Exception:
            logger.error(f'Failed to process instruction [{i}/{n}] {instruction.as_dict()}')
            raise
    return processor

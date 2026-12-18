"""
Picometer routine file in a yaml file that contains a list of settings
and instructions to be sequentially executed by the parser.
In accordance with the yaml format, the file can comprise several
"yaml files" / "picometer routines" seperated by "\n---".
However, these "files"/"routines" are ultimately concatenated
and converted into a list of instructions.
"""
import abc
from collections import deque
from copy import deepcopy
from glob import glob
import logging
from pathlib import Path
from typing import Any, Union, Protocol

from numpy import rad2deg
import numpy as np
import pandas as pd
import yaml

from picometer.atom import group_registry, AtomSet, Locator
from picometer.formula import Formula
from picometer.models import ModelState, ModelStates
from picometer.shapes import ExplicitShape
from picometer.utility import set_values

logger = logging.getLogger(__name__)


# ~~~~~~~~~~~~~~~~~~~ INSTRUCTION AND ROUTINE DECLARATIONS ~~~~~~~~~~~~~~~~~~~ #


class Instruction:
    """An individual atomic instruction to be processed by the processor"""
    def __init__(self, raw_instruction: Union[dict, str] = None, /, **kwargs):
        input_ = {}
        if raw_instruction is not None:
            if isinstance(raw_instruction, str):
                input_.update({raw_instruction: {}})
            else:  # if isinstance(raw_instruction, dict)
                input_.update(raw_instruction)
        if kwargs:
            input_.update(kwargs)
        if len(input_) != 1:
            raise ValueError(f'{input_=} must contain exactly one key:value pair')
        self.keyword: str = next(iter(input_.keys()))
        self.raw_kwargs: Union[str, dict[str, Any]] = next(iter(input_.values()))

    def __eq__(self, other):
        if isinstance(other, Instruction):
            return self.handler == other.handler and self.kwargs == other.kwargs
        return NotImplemented

    def __repr__(self) -> str:
        return f'{self.__class__.__name__}({self.as_dict()})'

    @property
    def handler(self) -> 'type(BaseInstructionHandler)':
        return BaseInstructionHandlerType.REGISTRY[self.keyword]

    @property
    def kwargs(self) -> dict[str, Any]:
        expected_kwargs = self.handler.kwargs
        if expected_kwargs is None:
            return self.raw_kwargs
        kwargs_ = {ek_key: None for ek_key in expected_kwargs.keys()}
        if isinstance(self.raw_kwargs, dict):
            for raw_kwarg_key, raw_kwarg_value in self.raw_kwargs.items():
                if raw_kwarg_key not in expected_kwargs.keys():
                    raise KeyError(f'Unknown instruction argument: {raw_kwarg_key}')
                expected_kwarg_type = expected_kwargs[raw_kwarg_key]
                kwargs_[raw_kwarg_key] = expected_kwarg_type(raw_kwarg_value)
        else:  # if isinstance(self.raw_kwargs, str)
            expected_kwarg_key = list(expected_kwargs.keys())[0]
            expected_kwarg_type = list(expected_kwargs.values())[0]
            kwargs_[expected_kwarg_key] = expected_kwarg_type(self.raw_kwargs)
        return kwargs_

    def as_dict(self) -> dict[str: Union[str, dict]]:
        return {self.keyword: self.raw_kwargs}


class Routine(deque[Instruction]):
    """
    A queue of subsequent `Instruction`s to be executed by the processor.
    It can be created either in a single step from an input file,
    or by iteratively right-appending individual instructions.
    """

    @classmethod
    def concatenate(cls, routines: list['Routine']):
        new_routine = routines.pop(0) if routines else Routine()
        while routines:
            new_routine.append(Instruction('clear'))
            new_routine.extend(routines.pop(0))
        return cls(new_routine)

    @classmethod
    def from_dict(cls, dict_: dict) -> 'Routine':
        new_routine = []
        if settings := dict_.get('settings'):
            for k, v in settings.items():
                new_routine.append(Instruction(set={k: v}))
        if instructions := dict_.get('instructions'):
            for raw_instruction in instructions:
                new_routine.append(Instruction(raw_instruction))
        return cls(new_routine)

    @classmethod
    def from_string(cls, text: str) -> 'Routine':
        yaml_segments = yaml.load_all(text, yaml.SafeLoader)
        return cls.concatenate([cls.from_dict(y) for y in yaml_segments])

    @classmethod
    def from_yaml(cls, path: Union[str, Path]) -> 'Routine':
        with open(path, 'r') as yaml_file:
            return cls.from_string(yaml_file.read())

    def as_dict(self) -> dict[str, list[dict]]:
        return {'instructions': [i.as_dict() for i in self]}

    def to_yaml(self, path: Union[str, Path]) -> None:
        with open(path, 'w') as yaml_file:
            yaml.dump(self.as_dict(), yaml_file)


# ~~~~~~~~~~~~~~~~~~~ INSTRUCTION REGISTRY AND BASE CLASSES ~~~~~~~~~~~~~~~~~~ #


class ProcessorProtocol(Protocol):
    evaluation_table: pd.DataFrame
    history: Routine
    model_states: ModelStates
    selection: list[Locator]
    settings: dict[str, Any]


class BaseInstructionHandlerType(type):
    """Metaclass that automatically registers new handlers in `REGISTRY`"""
    REGISTRY = {}

    def __new__(mcs, *args, **kwargs) -> 'BaseInstructionHandlerType':
        new_cls = type.__new__(mcs, *args, **kwargs)
        if name := getattr(new_cls, 'name', ''):
            mcs.REGISTRY[name] = new_cls
        return new_cls


class BaseInstructionHandler(metaclass=BaseInstructionHandlerType):
    """
    Base `InstructionHandler` class to be used for managing all instructions.
    Must define the following attributes and methods:
    - `name`: if given, auto-registers handler in the REGISTRY
    - `kwargs`: if given, auto-converts string arguments into dict
    - `handle()`: the method called be processor to handle instruction
    """

    # Abstract class attributes and methods to be defined by all child handlers

    name: str = None
    kwargs: dict[str: type] = None

    @abc.abstractmethod
    def handle(self, instruction: Instruction) -> None:
        """Alter the state of the processor according to the instruction"""

    # Common base methods accessible to all child handlers

    def __init__(self, processor: ProcessorProtocol) -> None:
        self.processor = processor

    def clear_selection(self):
        self.processor.selection = []
        logger.debug('Cleared selection')

    def clear_selection_after_use(self) -> None:
        if self.processor.settings.get('clear_selection_after_use'):
            self.clear_selection()


class SerialInstructionHandler(BaseInstructionHandler):
    """Handlers that handle model states independently and exhausts selection"""
    def handle(self, instruction: Instruction) -> None:
        for ms_key, ms in self.processor.model_states.items():
            self.handle_one(instruction, ms_key, ms)
        self.clear_selection_after_use()

    @abc.abstractmethod
    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        """Abstract function to handle a process a single model state"""

    def _write_shape(self, ms_key: str, label: str, shape: ExplicitShape) -> None:
        """If `auto_write_shapes`, write Cartesian origin & direction to table"""
        if not self.processor.settings['auto_write_shapes']:
            return
        et = self.processor.evaluation_table
        for vector_name in ['origin', 'direction']:
            vector = getattr(shape, vector_name)
            for axis, value in zip('xyz', vector):
                set_values(et, ms_key, f'{label}_{vector_name}_{axis}', value)

    def _collect_shapes(self, ms: ModelState) -> list[ExplicitShape]:
        shapes = []
        for locator in self.processor.selection:
            if (shape_label := locator.label) in ms.shapes:
                shapes.append(ms.shapes[shape_label])
            else:
                shapes.append(ms.nodes.locate([locator]))
        return shapes


# ~~~~~~~~~~~~~~~~~~~~ CONCRETE INSTRUCTIONS DECLARATIONS ~~~~~~~~~~~~~~~~~~~~ #


class LoadInstructionHandler(BaseInstructionHandler):
    name = 'load'
    kwargs = dict(cif=str, cov=str, block=str)

    def handle(self, instruction: Instruction) -> None:
        cif_path = instruction.kwargs['cif']
        cov_path = instruction.kwargs['cov']
        block_name = instruction.kwargs['block']
        if Path(cif_path).is_file() and (cov_path is None or Path(cov_path).is_file()):
            self._load_model_state(cif_path, cov_path, block_name)
        else:
            cif_paths = sorted(glob(cif_path))
            cov_paths = sorted(glob(cov_path)) if cov_path else [None] * len(cif_paths)
            if not cif_paths:
                logger.warning(f'No files match cif {cif_path!r}, nothing loaded')
            elif not cov_paths:
                logger.warning(f'No files match cov {cov_path!r}, nothing loaded')
            for cif, cov in zip(cif_paths, cov_paths):
                self._load_model_state(cif, cov, block_name)

    def _load_model_state(self, cif_path, cov_path, block_name) -> None:
        atoms = AtomSet.from_paths(
            cif_path, cov_path, block_name,
            uncertainties_force=self.processor.settings['uncertainties_force'],
            uncertainties_allow=self.processor.settings['uncertainties_allow'],
        )
        label = cif_path + (':' + block_name if block_name else '')
        self.processor.model_states[label] = ModelState(atoms=atoms)
        logger.info(f'Loaded model state {label}')

        if self.processor.settings['complete_uiso_from_umatrix']:
            if 'U11' in atoms.table.columns:
                if 'Uiso' not in atoms.table.columns:
                    atoms.table['Uiso'] = pd.NA
                u_equiv = pd.Series(atoms.u_equivalent, index=atoms.table.index)
                mask = atoms.table['Uiso'].isna()
                set_values(atoms.table, mask, 'Uiso', u_equiv[mask])

        if self.processor.settings['complete_umatrix_from_uiso']:
            u_columns = ['U11', 'U12', 'U13', 'U22', 'U23', 'U33']
            if 'Uiso' in atoms.table.columns:
                for col in u_columns:
                    if col not in atoms.table.columns:
                        atoms.table[col] = pd.NA
                mask1 = atoms.table['Uiso'].notna()
                mask2 = atoms.table[['U11', 'U22', 'U33']].isna().all(axis=1)
                # based on http://dx.doi.org/10.1107/S0021889802008580
                n_mat = np.diag([atoms.base.a_r, atoms.base.b_r, atoms.base.c_r])
                n_inv = np.linalg.inv(n_mat)
                u_star = (m := np.linalg.inv(atoms.base.A_d.T)) @ m.T
                u_cif = n_inv @ u_star @ n_inv.T
                for atom_label in atoms.table.index[mask1 & mask2]:
                    u_atom = atoms.table.at[atom_label, 'Uiso'] * u_cif
                    set_values(atoms.table, atom_label, u_columns, u_atom[np.triu_indices(3)])

        if not self.processor.settings['auto_write_unit_cell']:
            return
        et = self.processor.evaluation_table
        set_values(et, label, 'unit_cell_a', atoms.base.a_d)
        set_values(et, label, 'unit_cell_b', atoms.base.b_d)
        set_values(et, label, 'unit_cell_c', atoms.base.c_d)
        set_values(et, label, 'unit_cell_al', rad2deg(atoms.base.al_d))
        set_values(et, label, 'unit_cell_be', rad2deg(atoms.base.be_d))
        set_values(et, label, 'unit_cell_ga', rad2deg(atoms.base.ga_d))
        set_values(et, label, 'unit_cell_v', atoms.base.v_d)


class SelectInstructionHandler(BaseInstructionHandler):
    name = 'select'
    kwargs = dict(label=str, symm=str, at=Locator)

    def handle(self, instruction: Instruction) -> None:
        loc = Locator.from_dict(instruction.kwargs)
        if loc:
            self.processor.selection.append(loc)
            logger.debug(f'Added {loc} to current selection')
        else:
            self.clear_selection()


class RecenterInstructionHandler(BaseInstructionHandler):
    name = 'recenter'
    kwargs = dict(label=str, symm=str, at=Locator)

    def handle(self, instruction: Instruction) -> None:
        new_center = [Locator.from_dict(instruction.kwargs)]
        new_locators = [Locator.from_dict(dict(loc._asdict(), at=new_center))
                        for loc in self.processor.selection]
        self.processor.selection = new_locators
        logger.debug(f'Recentered selection, current: {self.processor.selection}')


class GroupInstructionHandler(BaseInstructionHandler):
    name = 'group'
    kwargs = dict(label=str)

    def handle(self, instruction: Instruction) -> None:
        group = deepcopy(self.processor.selection)
        label = instruction.kwargs['label']
        group_registry[label] = group
        logger.debug(f'Defined new group {label} from selection {group}')
        self.clear_selection_after_use()


class CentroidInstructionHandler(SerialInstructionHandler):
    name = 'centroid'
    kwargs = dict(label=str)

    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        label = instruction.kwargs['label']
        focus = ms.nodes.locate(self.processor.selection)
        c_fract = focus.fractionalise(focus.centroid)
        c_atoms = {'label': [label], 'x': [c_fract[0]],
                   'y': [c_fract[1]], 'z': [c_fract[2]], }
        atoms = pd.DataFrame(c_atoms).set_index('label')  # from_records(dict) deprecated in pandas 3
        centroid = AtomSet(focus.base, atoms)
        ms.centroids += centroid
        logger.debug(f'Defined centroid {label}: {centroid} for model state {ms_key}')


class LineInstructionHandler(SerialInstructionHandler):
    name = 'line'
    kwargs = dict(label=str)

    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        label = instruction.kwargs['label']
        focus = ms.nodes.locate(self.processor.selection)
        line = focus.line
        ms.shapes[label] = line
        self._write_shape(ms_key, label, line)
        logger.debug(f'Defined line {label}: {line} for model state {ms_key}')


class PlaneInstructionsHandler(SerialInstructionHandler):
    name = 'plane'
    kwargs = dict(label=str)

    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        label = instruction.kwargs['label']
        focus = ms.nodes.locate(self.processor.selection)
        plane = focus.plane
        ms.shapes[label] = plane
        self._write_shape(ms_key, label, plane)
        logger.debug(f'Defined plane {label}: {plane} for model state {ms_key}')


class CoordinatesInstructionHandler(SerialInstructionHandler):
    name = 'coordinates'
    kwargs = None

    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        focus = ms.nodes.locate(self.processor.selection)
        for label, coords in focus.table.iterrows():
            set_values(self.processor.evaluation_table, ms_key, label + '_x', coords.x)
            set_values(self.processor.evaluation_table, ms_key, label + '_y', coords.y)
            set_values(self.processor.evaluation_table, ms_key, label + '_z', coords.z)
        logger.debug(f'Noted coordinates for current selection in model state {ms_key}')


class DisplacementInstructionHandler(SerialInstructionHandler):
    name = 'displacement'
    kwargs = None

    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        focus = ms.nodes.locate(self.processor.selection)
        assert len(focus) > 0
        for label, displacements in focus.table.iterrows():
            for suffix in 'Uiso U11 U22 U33 U23 U13 U12'.split():
                label_ = label + '_' + suffix
                value = getattr(displacements, suffix, None)
                if value is not None:
                    set_values(self.processor.evaluation_table, ms_key, label_, value)
        if self.processor.settings['displacement_get_cartesian_eigenvalues']:
            for label, es in zip(focus.table.index, focus.u_cartesian_eigenvalues):
                for e, suffix in zip(es, ['Uce1', 'Uce2', 'Uce3']):
                    label_ = label + '_' + suffix
                    set_values(self.processor.evaluation_table, ms_key, label_, e)
        logger.debug(f'Noted displacement for current selection in model state {ms_key}')


class DistanceInstructionHandler(SerialInstructionHandler):
    name = 'distance'
    kwargs = dict(label=str)

    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        label = instruction.kwargs['label']
        shapes = self._collect_shapes(ms)
        assert len(shapes) == 2
        distance = shapes[0].distance(shapes[1])
        set_values(self.processor.evaluation_table, ms_key, label, distance)
        logger.debug(f'Evaluated distance {label}: {distance} for model state {ms_key}')


class AngleInstructionHandler(SerialInstructionHandler):
    name = 'angle'
    kwargs = dict(label=str)

    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        label = instruction.kwargs['label']
        shapes = self._collect_shapes(ms)
        assert len(shapes)
        angle = shapes[0].angle(*shapes[1:])
        set_values(self.processor.evaluation_table, ms_key, label, angle)
        logger.debug(f'Evaluated angle {label}: {angle} for model state {ms_key}')


class DihedralInstructionHandler(SerialInstructionHandler):
    name = 'dihedral'
    kwargs = dict(label=str)

    def handle_one(self, instruction: Instruction, ms_key: str, ms: ModelState) -> None:
        label = instruction.kwargs['label']
        shapes = self._collect_shapes(ms)
        assert len(shapes) == 4 and all(s.kind is s.Kind.spatial for s in shapes)
        dihedral = shapes[0].dihedral(*shapes[1:])  # noqa: shapes: list[AtomSet]
        set_values(self.processor.evaluation_table, ms_key, label, dihedral)
        logger.debug(f'Evaluated dihedral {label}: {dihedral} for model state {ms_key}')


class EquationInstructionHandler(BaseInstructionHandler):
    """
    Evaluate `formula` for every row of the evaluation table and store
    the result in a new column `label`, e.g. a lateral offset:
    `equation: {label: distL, formula: "sqrt(distO**2 - distV**2)"}`.
    See `picometer.formula` for the allowed syntax. The current
    selection is neither used nor cleared.
    """
    name = 'equation'
    kwargs = dict(label=str, formula=str)

    def handle(self, instruction: Instruction) -> None:
        label: str = instruction.kwargs['label']
        if instruction.kwargs['formula'] is None:
            raise ValueError(f'Equation {label!r} needs a formula: '
                             f'use {{label: {label}, formula: ...}}')
        formula = Formula(instruction.kwargs['formula'])
        et = self.processor.evaluation_table
        results = {row_key: formula.evaluate(row.to_dict())
                   for row_key, row in et.iterrows()}
        for row_key, value in results.items():
            set_values(et, row_key, label, value)
            logger.debug(f'Evaluated equation {label}: {value} for {row_key}')


class ReadInstructionHandler(BaseInstructionHandler):
    name = 'read'
    kwargs = dict(path=Path)

    def handle(self, instruction: Instruction) -> None:
        path = Path(instruction.kwargs['path'])
        paths = [path] if path.is_file() else sorted(glob(str(path)))
        for path in paths:
            self._read_table(str(path))

    def _read_table(self, path: str) -> None:
        old = self.processor.evaluation_table
        new = pd.read_csv(path, index_col=0)

        if old.empty:
            self.processor.evaluation_table = new
        else:
            index = old.index.union(new.index)
            columns = old.columns.union(new.columns)
            old = old.reindex(index=index, columns=columns).astype(object)
            old.update(new.astype(object))  # pandas 3: '1.0+/-0.1' str in float column
            old = old.infer_objects()
            self.processor.evaluation_table = old

        logger.info(f'Loaded evaluation table from {path}')


class WriteInstructionHandler(BaseInstructionHandler):
    name = 'write'
    kwargs = dict(path=Path)

    def handle(self, instruction: Instruction) -> None:
        path = instruction.kwargs['path']
        self.processor.evaluation_table.to_csv(path_or_buf=path)
        logger.info(f'Saved current evaluation table to {path}')


class ClearInstructionHandler(BaseInstructionHandler):
    name = 'clear'
    kwargs = dict()

    def handle(self, instruction: Instruction) -> None:
        self.processor.__init__()
        logger.debug('Reinitialized processor')


class SetInstructionHandler(BaseInstructionHandler):
    name = 'set'
    kwargs = None  # any kwarg is acceptable

    def handle(self, instruction: Instruction) -> None:
        new_settings = instruction.raw_kwargs
        self.processor.settings.update(new_settings)

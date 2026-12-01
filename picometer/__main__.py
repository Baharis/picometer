from argparse import ArgumentParser, Namespace
from picometer import __version__
from picometer.instructions import Routine
from picometer.logging_ import add_file_handler, add_stream_handler, logger
from picometer.process import process
import sys


def parse_args() -> Namespace:
    """Parse provided arguments if program was run directly from the CLI"""
    desc = 'Precisely define and measure across multiple crystal structures'
    author = 'Author: Daniel Tchoń, baharis @ GitHub'
    ap = ArgumentParser(prog='picometer', description=desc, epilog=author)
    ap.add_argument('--version', action='version',
                    version=f'%(prog)s {__version__}')
    ap.add_argument('filename', help='Path to yaml file with routine '
                                     'settings and instructions')
    ap.add_argument('-v', '--verbose', action='count', default=0,
                    help='Print more to the terminal: -v progress, -vv picometer '
                         'debug and other INFO, -vvv debug of all libraries')
    if len(sys.argv) == 1:
        ap.print_help(sys.stderr)
        sys.exit(1)
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    if filename := args.filename:
        add_file_handler('picometer.log')
        add_stream_handler(verbosity=args.verbose)
        try:
            routine = Routine.from_yaml(filename)
            process(routine)
        except Exception:
            logger.exception(f'Picometer failed to process {filename}')
            return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())

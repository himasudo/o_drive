"""The o_drive command."""

import argparse

from . import __version__


def parser():
    top = argparse.ArgumentParser(prog="o_drive", description="See and free up space across your devices and accounts.")
    top.add_argument("--version", action="version", version="o_drive " + __version__)
    return top


def main(argv=None):
    top = parser()
    top.parse_args(argv)
    top.print_help()
    return 0

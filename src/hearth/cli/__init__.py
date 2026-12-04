"""Command-line facade for the local service and its diagnostics."""

# Registration order is the order `hearth --help` prints: common first (its import loads
# the offer commands), then page, site and service commands. Keep this order, not the sorted one.
# isort: off
from hearth.cli import common as common
from hearth.cli import page_commands as page_commands
from hearth.cli import site_commands as site_commands
from hearth.cli import service_commands as service_commands
from hearth.cli.common import app as app
# isort: on

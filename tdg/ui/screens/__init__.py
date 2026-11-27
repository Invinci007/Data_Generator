from .columns import ColumnsScreen
from .connect import ConnectScreen
from .prereq import PrereqScreen
from .preview import PreviewScreen
from .report import ReportScreen
from .run import RunScreen
from .settings import SettingsScreen
from .tables import TablesScreen

STEPS = [
    ("Prerequisites", PrereqScreen),
    ("Connect", ConnectScreen),
    ("Tables", TablesScreen),
    ("Columns", ColumnsScreen),
    ("Settings", SettingsScreen),
    ("Preview", PreviewScreen),
    ("Run", RunScreen),
    ("Report", ReportScreen),
]

import os

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.path.join(BASE_DIR, "instance", "app.db")

class Config:
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-change-me")
    _db_url = os.environ.get("DATABASE_URL")
    if _db_url and _db_url.startswith("postgres://"):
        _db_url = _db_url.replace("postgres://", "postgresql://", 1)
    SQLALCHEMY_DATABASE_URI = _db_url or f"sqlite:///{DB_PATH}"
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    UPLOAD_FOLDER = os.environ.get("UPLOAD_FOLDER", os.path.join(BASE_DIR, "uploads"))
    RECEIPT_FROM_NAME = os.environ.get("RECEIPT_FROM_NAME", "Your Nonprofit Name")
    RECEIPT_FROM_ADDRESS = os.environ.get("RECEIPT_FROM_ADDRESS", "Your Address Line 1, City, State ZIP")
    RECEIPT_EIN = os.environ.get("RECEIPT_EIN", "XX-XXXXXXX")

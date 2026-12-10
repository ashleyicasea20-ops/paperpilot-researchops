"""Production bootstrap invariants, without database or provider connections."""
import hashlib
import importlib.util
from pathlib import Path
import pytest
from app.core.config import get_settings,get_auth_settings
from app.embeddings.config import get_embedding_settings
from app.chat.config import get_chat_settings
from app.uploads.config import get_upload_settings

@pytest.fixture
def bootstrap(monkeypatch,tmp_path,recovery_runtime):
    module_path=Path(__file__).parents[1]/'deploy/entrypoint.py'
    spec=importlib.util.spec_from_file_location('container_entrypoint',module_path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    for key in ('DB_PASSWORD_FILE','JWT_SECRET_KEY_FILE','DASHSCOPE_API_KEY','DEEPSEEK_API_KEY','DASHSCOPE_API_KEY_FILE','DEEPSEEK_API_KEY_FILE','NEXT_PUBLIC_TEST_MODE','PAPERPILOT_TEST_MODE','PAPERPILOT_FAKE_PROVIDER','JWT_ISSUER','JWT_AUDIENCE'):
        monkeypatch.delenv(key,raising=False)
    from app.admission.config import policy
    monkeypatch.setenv('PAPERPILOT_ADMISSION_TRUSTED_PROXIES','127.0.0.1/32');monkeypatch.setenv('PAPERPILOT_ADMISSION_REGISTRATION','closed');monkeypatch.setenv('PAPERPILOT_ADMISSION_ENABLED','true');policy.cache_clear()
    root=tmp_path/'private';root.mkdir(mode=0o700)
    values=dict(DB_PASSWORD='synthetic-db-password',DB_USER='paperpilot_app',JWT_SECRET_KEY=hashlib.sha256(b'Stage07 synthetic signing material').hexdigest(),PAPERPILOT_RUNTIME='production',ALLOWED_HOSTS='localhost,127.0.0.1',PAPERPILOT_UPLOAD_STORAGE_ROOT=str(root),PAPERPILOT_EMBEDDING_ENABLED='false',PAPERPILOT_CHAT_ENABLED='false')
    for key,value in values.items():monkeypatch.setenv(key,value)
    for fn in (get_settings,get_auth_settings,get_embedding_settings,get_chat_settings,get_upload_settings):fn.cache_clear()
    yield module
    policy.cache_clear()
    for fn in (get_settings,get_auth_settings,get_embedding_settings,get_chat_settings,get_upload_settings):fn.cache_clear()

def test_private_storage_and_production_startup_without_models(bootstrap):
    assert bootstrap.configure()==['localhost','127.0.0.1']

@pytest.mark.parametrize(('key','value'),[('DB_USER','paperpilot_owner'),('PAPERPILOT_RUNTIME','acceptance'),('ALLOWED_HOSTS','*'),('NEXT_PUBLIC_TEST_MODE','mock'),('PAPERPILOT_FAKE_PROVIDER','true'),('JWT_ISSUER','other-issuer'),('JWT_AUDIENCE','other-audience')])
def test_unsafe_production_configuration_fails_closed(bootstrap,monkeypatch,key,value):
    monkeypatch.setenv(key,value)
    with pytest.raises(RuntimeError):bootstrap.configure()

def test_secret_file_cannot_silently_override_environment(bootstrap,monkeypatch,tmp_path):
    file=tmp_path/'password';file.write_text('synthetic-file-password')
    monkeypatch.setenv('DB_PASSWORD_FILE',str(file))
    with pytest.raises(RuntimeError,match='Ambiguous'):bootstrap.load_secrets()

def test_missing_jwt_fails_before_server(bootstrap,monkeypatch):
    monkeypatch.delenv('JWT_SECRET_KEY')
    with pytest.raises(Exception):bootstrap.configure()


@pytest.mark.parametrize("layout", ["backend", "app"])
def test_private_storage_outside_source_in_native_and_flattened_layout(monkeypatch, tmp_path, layout):
    from app.uploads.config import UploadSettings
    from pydantic import ValidationError
    backend = tmp_path / "checkout" / layout
    monkeypatch.setattr("app.uploads.config.BACKEND_DIR", backend)
    private = tmp_path / "private"
    assert UploadSettings(storage_root=private, _env_file=None).storage_root == private
    with pytest.raises(ValidationError):
        UploadSettings(storage_root=backend / "uploads", _env_file=None)
    if layout == "backend":
        with pytest.raises(ValidationError):
            UploadSettings(storage_root=backend.parent / "frontend", _env_file=None)

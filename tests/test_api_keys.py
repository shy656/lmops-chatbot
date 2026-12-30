"""用户 API Key（BYOK）测试：加密存储、脱敏返回、权限隔离、未填 Key 拦截。"""

from types import SimpleNamespace

import pytest

from internal.service import key_vault, storage
from internal.service.llm_factory import LLMFactory, MissingApiKeyError

TEST_KEY = "sk-test-1234567890abcdefghijklmn"


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_key_vault_encrypt_mask_validate():
    assert key_vault.mask_api_key(TEST_KEY) == "sk-****klmn"
    assert key_vault.mask_api_key("short") == "****"

    cipher = key_vault.encrypt_api_key(TEST_KEY)
    assert cipher != TEST_KEY and TEST_KEY not in cipher
    assert key_vault.decrypt_api_key(cipher) == TEST_KEY

    assert key_vault.validate_api_key("  " + TEST_KEY + " ") == TEST_KEY
    for bad in ("", "sk-short", "sk-has space 1234567890abcdef", "x" * 300):
        with pytest.raises(ValueError):
            key_vault.validate_api_key(bad)


def test_api_key_endpoints_encrypt_and_mask(client, register, login):
    register("alice")  # admin
    register("bob")    # normal user
    hb = _auth(login("bob"))
    bob_id = storage.get_user_by_username("bob")["id"]

    r = client.get("/api-keys", headers=hb)
    assert r.status_code == 200
    assert r.get_json()["providers"]["deepseek"]["configured"] is False

    # 非法 Key 被拒
    r = client.put("/api-keys/deepseek", headers=hb, json={"api_key": "bad"})
    assert r.status_code == 400

    # 保存合法 Key：响应只给打码提示，不含明文
    r = client.put("/api-keys/deepseek", headers=hb, json={"api_key": TEST_KEY})
    assert r.status_code == 200
    body = r.get_json()
    assert body["hint"] == "sk-****klmn" and TEST_KEY not in r.get_data(as_text=True)

    # 数据库只存密文
    row = storage.get_user_api_key(bob_id, "deepseek")
    assert row is not None and TEST_KEY not in row["key_ciphertext"]
    assert row["key_ciphertext"] != TEST_KEY

    r = client.get("/api-keys", headers=hb)
    data = r.get_json()["providers"]["deepseek"]
    assert data["configured"] is True and data["hint"] == "sk-****klmn"
    assert TEST_KEY not in r.get_data(as_text=True)
    assert "key_ciphertext" not in r.get_data(as_text=True)

    # 删除后恢复未配置
    r = client.delete("/api-keys/deepseek", headers=hb)
    assert r.status_code == 200
    assert client.get("/api-keys", headers=hb).get_json()["providers"]["deepseek"]["configured"] is False
    assert storage.get_user_api_key(bob_id, "deepseek") is None


def test_api_keys_isolated_between_users(client, register, login):
    register("alice")
    register("bob")
    ha, hb = _auth(login("alice")), _auth(login("bob"))
    client.put("/api-keys/deepseek", headers=hb, json={"api_key": TEST_KEY})
    assert client.get("/api-keys", headers=ha).get_json()["providers"]["deepseek"]["configured"] is False


def test_normal_user_cannot_chat_without_api_key(client, register, login):
    register("alice")  # admin
    register("bob")    # user
    hb = _auth(login("bob"))
    r = client.post("/chat", headers=hb, json={"message": "你好"})
    assert r.status_code == 400
    assert "DeepSeek API Key" in r.get_json()["error"]


def test_llm_factory_resolution_rules(client, register):
    register("alice")  # admin
    register("bob")    # user
    alice_id = storage.get_user_by_username("alice")["id"]
    bob_id = storage.get_user_by_username("bob")["id"]

    settings = SimpleNamespace(
        deepseek_api_key="platform-key",
        deepseek_model="deepseek-chat",
        deepseek_base_url="https://api.deepseek.com",
        require_user_api_key=True,
    )
    factory = LLMFactory(settings)

    # 管理员未填 Key：可回退平台 Key
    assert factory._resolve_api_key(alice_id) == "platform-key"
    # 普通用户未填 Key：报错
    with pytest.raises(MissingApiKeyError):
        factory._resolve_api_key(bob_id)

    # 普通用户填写自己的 Key：用用户自己的
    storage.set_user_api_key(bob_id, "deepseek", key_vault.encrypt_api_key(TEST_KEY), key_vault.mask_api_key(TEST_KEY))
    assert factory._resolve_api_key(bob_id) == TEST_KEY
    # 管理员也填了自己的 Key：用户自己的优先于平台 Key
    own_admin_key = "sk-admin-1234567890abcdefghij"
    storage.set_user_api_key(alice_id, "deepseek", key_vault.encrypt_api_key(own_admin_key), key_vault.mask_api_key(own_admin_key))
    assert factory._resolve_api_key(alice_id) == own_admin_key

    # 关闭强制自带 Key 时，普通用户可回退平台 Key
    relaxed = LLMFactory(SimpleNamespace(**{**settings.__dict__, "require_user_api_key": False}))
    storage.delete_user_api_key(bob_id, "deepseek")
    assert relaxed._resolve_api_key(bob_id) == "platform-key"

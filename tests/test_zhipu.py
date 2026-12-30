"""可选智谱 Key 测试：按用户解析、保存脱敏、无 Key 时不写向量。"""

from types import SimpleNamespace

from internal.service import key_vault, storage
from internal.service.rag_service import RagService

ZHIPU_KEY = "zp-test-1234567890abcdefghij"


def _auth(token):
    return {"Authorization": f"Bearer {token}"}


def _settings(**overrides):
    base = dict(
        zhipu_api_key="platform-zhipu-key",
        zhipu_embedding_model="embedding-2",
        zhipu_base_url="https://open.bigmodel.cn/api/paas/v4/",
        require_user_zhipu_key=True,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


def test_zhipu_key_resolution_rules(client, register):
    register("alice")  # 管理员
    register("bob")    # 普通用户
    alice_id = storage.get_user_by_username("alice")["id"]
    bob_id = storage.get_user_by_username("bob")["id"]

    rag = RagService(_settings())
    # 管理员未填自己的 Key：可回退平台 Key
    assert rag.enabled_for(alice_id) is True
    assert rag._resolve_zhipu_key(alice_id) == "platform-zhipu-key"
    # 普通用户未填 Key：不回退平台 Key（降级为关键词检索）
    assert rag.enabled_for(bob_id) is False
    assert rag._embeddings_for(bob_id) is None

    # 普通用户填写自己的智谱 Key：启用语义检索并使用自己的 Key
    storage.set_user_api_key(
        bob_id, "zhipu", key_vault.encrypt_api_key(ZHIPU_KEY), key_vault.mask_api_key(ZHIPU_KEY)
    )
    assert rag.enabled_for(bob_id) is True
    assert rag._resolve_zhipu_key(bob_id) == ZHIPU_KEY

    # 关闭「必须自备智谱 Key」时，普通用户可回退平台 Key
    storage.delete_user_api_key(bob_id, "zhipu")
    relaxed = RagService(_settings(require_user_zhipu_key=False))
    assert relaxed._resolve_zhipu_key(bob_id) == "platform-zhipu-key"

    # 平台本身没有配置智谱 Key：即便允许回退也不启用
    no_platform = RagService(_settings(zhipu_api_key=None, require_user_zhipu_key=False))
    assert no_platform.enabled_for(bob_id) is False


def test_zhipu_api_key_endpoint_and_isolation(client, register, login):
    register("alice")
    register("bob")
    ha, hb = _auth(login("alice")), _auth(login("bob"))
    bob_id = storage.get_user_by_username("bob")["id"]

    # 初始：两个 provider 都未配置
    providers = client.get("/api-keys", headers=hb).get_json()["providers"]
    assert providers["deepseek"]["configured"] is False
    assert providers["zhipu"]["configured"] is False

    r = client.put("/api-keys/zhipu", headers=hb, json={"api_key": ZHIPU_KEY})
    assert r.status_code == 200
    body = r.get_json()
    assert body["configured"] is True and body["hint"] == "zp-****ghij"
    assert body["reindexing"] is True
    assert ZHIPU_KEY not in r.get_data(as_text=True)

    row = storage.get_user_api_key(bob_id, "zhipu")
    assert row is not None and ZHIPU_KEY not in row["key_ciphertext"]

    # 隔离：管理员看不到 bob 的 Key
    providers_a = client.get("/api-keys", headers=ha).get_json()["providers"]
    assert providers_a["zhipu"]["configured"] is False
    assert client.get("/api-keys", headers=hb).get_json()["providers"]["zhipu"]["hint"] == "zp-****ghij"

    # 删除
    assert client.delete("/api-keys/zhipu", headers=hb).status_code == 200
    assert storage.get_user_api_key(bob_id, "zhipu") is None

    # 非法 provider / 非法 Key
    assert client.put("/api-keys/unknown", headers=hb, json={"api_key": ZHIPU_KEY}).status_code == 400
    assert client.put("/api-keys/zhipu", headers=hb, json={"api_key": "bad"}).status_code == 400


class _Store:
    def __init__(self):
        self.called = False

    def delete(self, **kwargs):
        pass

    def add_texts(self, **kwargs):
        self.called = True


class _FakeEmbeddings:
    def embed_documents(self, texts):
        return [[0.1, 0.2] for _ in texts]

    def embed_query(self, text):
        return [0.1, 0.2]


def test_rag_skips_vectors_without_own_key_then_writes_after_saving(client, register, real_rag_methods):
    register("alice")
    register("bob")
    bob_id = storage.get_user_by_username("bob")["id"]

    rag = RagService(_settings())
    rag._store = _Store()
    rag._memory_store = _Store()
    rag._embeddings_for = lambda user_id: _FakeEmbeddings() if rag.enabled_for(user_id) else None

    # 普通用户未填智谱 Key：不写入向量（降级关键词检索），不消耗平台 embedding 额度
    rag.add_document(bob_id, 1, "文档", "内容")
    rag.add_memory(bob_id, "记忆", 1)
    assert rag._store.called is False and rag._memory_store.called is False

    # 用户填入自己的 Key 后：正常写入向量
    storage.set_user_api_key(
        bob_id, "zhipu", key_vault.encrypt_api_key(ZHIPU_KEY), key_vault.mask_api_key(ZHIPU_KEY)
    )
    rag.add_document(bob_id, 1, "文档", "内容")
    rag.add_memory(bob_id, "记忆", 1)
    assert rag._store.called is True and rag._memory_store.called is True

"""内容审核服务：输入/输出把关（规则快筛 + 可选 LLM 细判）。"""

import logging
from dataclasses import dataclass

from injector import inject
from pydantic import BaseModel, Field

from config.settings import Settings
from internal.service import storage
from internal.service.llm_factory import LLMFactory, MissingApiKeyError
from internal.service.usage import UsageCollector, record_usage

logger = logging.getLogger(__name__)


class ModerationResult(BaseModel):
    is_safe: bool = Field(description="内容是否安全")
    reason: str = Field(description="不安全时的原因")


@inject
@dataclass
class ModerationService:
    """内容审核：规则（快、免费、兜底）+ LLM（准、可配置开启）。"""

    llm_factory: LLMFactory
    settings: Settings

    # 示例敏感词（生产环境应放到配置/数据库，可动态维护，而不是写死在代码里）
    BLOCKED_WORDS = ["暴力", "色情", "赌博", "毒品", "自杀"]

    def check_input(self, text: str, user_id: int | None = None) -> str | None:
        """审核用户输入。返回 None 表示通过，否则返回拦截原因。"""
        # 1. 规则快筛：命中敏感词直接拦
        for w in self.BLOCKED_WORDS:
            if w in text:
                return "输入包含敏感内容，已拦截"

        # 2. LLM 细判：配置开启才做（每次多一次 LLM 调用，有成本/延迟；用量计入 kind=moderation）
        if storage.get_setting("moderation_llm", "0") == "1" and user_id is not None:
            collector = UsageCollector()
            try:
                llm = self.llm_factory.for_user(user_id)
                result = llm.with_structured_output(ModerationResult).invoke(
                    "判断这段用户输入是否安全（是否包含暴力、色情、政治敏感、辱骂、诱导违规等内容），只输出结果：\n"
                    + text,
                    config={"callbacks": [collector]},
                )
                if not result.is_safe:
                    return f"内容被审核拦截：{result.reason}"
            except MissingApiKeyError:
                # 用户还没填 Key：交给聊天主流程给出明确提示
                return None
            except Exception:
                # 审核本身故障时放行（fail-open），避免审核故障把聊天整个堵死
                logger.exception("LLM 内容审核失败，已按通过处理")
            finally:
                if user_id is not None and collector.entries:
                    record_usage(
                        self.settings, user_id, None, collector.entries, "moderation",
                        getattr(self.settings, "deepseek_model", ""),
                    )
        return None

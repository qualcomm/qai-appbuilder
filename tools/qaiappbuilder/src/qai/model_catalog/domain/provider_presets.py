# ---------------------------------------------------------------------
# Copyright (c) 2026 Qualcomm Technologies, Inc. and/or its subsidiaries.
# SPDX-License-Identifier: BSD-3-Clause
# ---------------------------------------------------------------------

"""Built-in cloud provider presets (endpoint info only).

A preset carries ONLY connection info (``base_url`` + where to get a key).
It deliberately lists NO models: the model list is fetched live from the
provider's ``/models`` endpoint (``ProbeProviderEndpointUseCase``), so a
vendor retiring/adding a model never requires an appbuilder release.

All ``base_url`` values are OpenAI-compatible (``POST {base_url}/chat/completions``),
the only wire protocol the chat stream speaks. Source: cc-switch
``codexProviderPresets.ts`` (2026-12-06); re-verify against vendor docs
before each release.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["ProviderPreset", "PROVIDER_PRESETS"]


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderPreset:
    id: str
    name: str
    name_zh: str
    region: str  # "cn" | "intl"
    category: str  # "cn_official" | "aggregator" | "official"
    base_url: str
    api_key_url: str
    requires_api_key: bool = True


PROVIDER_PRESETS: tuple[ProviderPreset, ...] = (
    ProviderPreset(id='deepseek', name='DeepSeek', name_zh='深度求索', region='cn', category='cn_official', base_url='https://api.deepseek.com', api_key_url='https://platform.deepseek.com/api_keys', requires_api_key=True),
    ProviderPreset(id='moonshot', name='Kimi', name_zh='月之暗面', region='cn', category='cn_official', base_url='https://api.moonshot.cn/v1', api_key_url='https://platform.kimi.com/console/api-keys', requires_api_key=True),
    ProviderPreset(id='moonshot-global', name='Kimi Global', name_zh='', region='intl', category='cn_official', base_url='https://api.moonshot.ai/v1', api_key_url='https://platform.kimi.ai/console/api-keys', requires_api_key=True),
    ProviderPreset(id='zhipu', name='Zhipu GLM', name_zh='智谱', region='cn', category='cn_official', base_url='https://open.bigmodel.cn/api/v1', api_key_url='https://bigmodel.cn/usercenter/proj-mgmt/apikeys', requires_api_key=True),
    ProviderPreset(id='zhipu-global', name='Z.ai GLM', name_zh='', region='intl', category='cn_official', base_url='https://api.z.ai/api/v1', api_key_url='https://z.ai/manage-apikey/apikey-list', requires_api_key=True),
    ProviderPreset(id='qwen', name='Qwen (Qianwen AI Platform)', name_zh='千问AI平台', region='cn', category='cn_official', base_url='https://maas.qianwenaiapi.com/compatible-mode/v1', api_key_url='https://platform.qianwenai.com/home/api-keys', requires_api_key=True),
    ProviderPreset(id='qwencloud', name='QwenCloud', name_zh='', region='intl', category='cn_official', base_url='https://ap-southeast-1.maas.qwencloudapi.com/compatible-mode/v1', api_key_url='https://home.qwencloud.com/api-keys', requires_api_key=True),
    ProviderPreset(id='volcengine', name='Volcengine Ark (Doubao)', name_zh='火山方舟 豆包', region='cn', category='cn_official', base_url='https://ark.cn-beijing.volces.com/api/v3', api_key_url='https://console.volcengine.com/ark/region:ark+cn-beijing/apiKey', requires_api_key=True),
    ProviderPreset(id='minimax', name='MiniMax', name_zh='稀宇', region='cn', category='cn_official', base_url='https://api.minimax.cn/v1', api_key_url='https://platform.minimax.cn/user-center/basic-information/interface-key', requires_api_key=True),
    ProviderPreset(id='minimax-global', name='MiniMax Global', name_zh='', region='intl', category='cn_official', base_url='https://api.minimax.io/v1', api_key_url='https://platform.minimax.io', requires_api_key=True),
    ProviderPreset(id='stepfun', name='StepFun', name_zh='阶跃星辰', region='cn', category='cn_official', base_url='https://api.stepfun.com/v1', api_key_url='https://platform.stepfun.com/interface-key', requires_api_key=True),
    ProviderPreset(id='baidu-qianfan', name='Baidu Qianfan', name_zh='百度千帆', region='cn', category='cn_official', base_url='https://qianfan.baidubce.com/v2', api_key_url='https://console.bce.baidu.com/qianfan/ais/console/applicationConsole/application', requires_api_key=True),
    ProviderPreset(id='tencent-hunyuan', name='Tencent Hunyuan', name_zh='腾讯混元', region='cn', category='cn_official', base_url='https://tokenhub.tencentmaas.com/v1', api_key_url='https://console.cloud.tencent.com/tokenhub/apikey', requires_api_key=True),
    ProviderPreset(id='xiaomi-mimo', name='Xiaomi MiMo', name_zh='小米 MiMo', region='cn', category='cn_official', base_url='https://api.xiaomimimo.com/v1', api_key_url='https://platform.xiaomimimo.com/#/console/api-keys', requires_api_key=True),
    ProviderPreset(id='longcat', name='LongCat', name_zh='美团 LongCat', region='cn', category='cn_official', base_url='https://api.longcat.chat/openai/v1', api_key_url='https://longcat.chat/platform/api_keys', requires_api_key=True),
    ProviderPreset(id='bailing', name='BaiLing', name_zh='蚂蚁百灵', region='cn', category='cn_official', base_url='https://api.ant-ling.com/v1', api_key_url='https://chat.ant-ling.com/open', requires_api_key=True),
    ProviderPreset(id='siliconflow', name='SiliconFlow', name_zh='硅基流动', region='cn', category='aggregator', base_url='https://api.siliconflow.cn/v1', api_key_url='https://cloud.siliconflow.cn/account/ak', requires_api_key=True),
    ProviderPreset(id='modelscope', name='ModelScope', name_zh='魔搭', region='cn', category='aggregator', base_url='https://api-inference.modelscope.cn/v1', api_key_url='https://modelscope.cn/my/myaccesstoken', requires_api_key=True),
    ProviderPreset(id='ppio', name='PPIO', name_zh='派欧云', region='cn', category='aggregator', base_url='https://api.ppio.com/openai/v1', api_key_url='https://ppio.com/settings/key-management', requires_api_key=True),
    ProviderPreset(id='moark', name='Moark', name_zh='模力方舟', region='cn', category='aggregator', base_url='https://moark.com/v1', api_key_url='https://moark.com/dashboard/tokens', requires_api_key=True),
    ProviderPreset(id='qiniu', name='Qiniu AI', name_zh='七牛云', region='cn', category='aggregator', base_url='https://api.qnaigc.com/v1', api_key_url='https://portal.qiniu.com/ai-inference/api-key', requires_api_key=True),
    ProviderPreset(id='openrouter', name='OpenRouter', name_zh='', region='intl', category='aggregator', base_url='https://openrouter.ai/api/v1', api_key_url='https://openrouter.ai/keys', requires_api_key=True),
    ProviderPreset(id='groq', name='Groq', name_zh='', region='intl', category='aggregator', base_url='https://api.groq.com/openai/v1', api_key_url='https://console.groq.com/keys', requires_api_key=True),
    ProviderPreset(id='mistral', name='Mistral AI', name_zh='', region='intl', category='official', base_url='https://api.mistral.ai/v1', api_key_url='https://console.mistral.ai/api-keys', requires_api_key=True),
    ProviderPreset(id='xai', name='xAI (Grok)', name_zh='', region='intl', category='official', base_url='https://api.x.ai/v1', api_key_url='https://console.x.ai', requires_api_key=True),
    ProviderPreset(id='openai', name='OpenAI', name_zh='', region='intl', category='official', base_url='https://api.openai.com/v1', api_key_url='https://platform.openai.com/api-keys', requires_api_key=True),
    # Qualcomm QGenie. Same id as ``QGENIE_PROVIDER_ID`` so the quota reader and
    # first-launch flow find the provider this preset creates. No public key page.
    ProviderPreset(id='qgenie', name='QGenie', name_zh='', region='intl', category='official', base_url='https://qgenie-api.qualcomm.com/v1', api_key_url='', requires_api_key=True),
)

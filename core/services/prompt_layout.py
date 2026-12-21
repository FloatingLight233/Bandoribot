"""Readable layout of the reply request, built from its actual wire messages."""
import re
from core.contracts import plain
from core.services.token_estimator import estimate

ASSEMBLY = [
    {'label': 'messages[0] · system', 'children': ['人设：A/soul、普通单元或精简单元', '角色说明', '安全规则', '回复风格', '对话时区的当前本地时间及 UTC 偏移', '任务工具使用说明、时区、按需查询目录的说明（启用时）', '核心统一回复协议（注册字段时）']},
    {'label': 'messages[1…n-1] · 历史消息，按时间排序', 'children': ['user / assistant 原始角色与消息顺序', '已选图片解析文本、音频转写文本', '工具历史：assistant.tool_calls → tool 结果（如有）']},
    {'label': 'messages[n] · user', 'children': ['当前用户档案 user.md（如有）', '动态上下文：世界观 → 用户记忆 → 会话记忆 → 摘要 → 关系等，通过预算后才加入', '当前发言人与引用、媒体线索及当前消息', '主动发言约束（如有）']},
    {'label': 'tools · 与 messages 并列的请求字段', 'children': ['本次允许调用的工具定义（如有）', '工具循环中追加 assistant 调用和 tool 结果，再交给主回复模型']},
]


def structure(messages, sections, tools):
    sections = plain(sections)
    nodes = []
    for index, message in enumerate(plain(messages)):
        content = message.get('content')
        parts = []
        if isinstance(content, str):
            # Partition actual content: every character belongs to one displayed part.
            cuts = {0, len(content)}
            labels = {}
            for section in sections:
                text = section['text']
                if not text:
                    continue
                position = content.find(text)
                if position >= 0:
                    cuts.update((position, position + len(text)))
                    labels[position] = section['id']
            for match in re.finditer(r'^\[[^\n\]]{1,100}\]', content, re.MULTILINE):
                cuts.add(match.start())
                labels.setdefault(match.start(), match.group())
            positions = sorted(cuts)
            for start, end in zip(positions, positions[1:]):
                text = content[start:end]
                parts.append({'label': labels.get(start, '正文 / 连接文本'), 'text':text,
                              'start':start, 'end':end, 'estimated_tokens':estimate(text)})
        nodes.append({'index':index, 'role':message['role'], 'parts':parts,
                      'message':message, 'estimated_tokens':estimate(content) if isinstance(content,str) else None})
    from core.services.prompt_budget import message_cost, definition_cost
    return {'messages':nodes, 'tools':plain(tools),'message_tokens':message_cost(messages),
            'tool_tokens':sum(definition_cost(t) for t in tools)}

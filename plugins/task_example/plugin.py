"""Runnable extension example. Only public registration and turn-bound task ports."""
from core.contracts import ToolSpec


def register(ctx):
    parameters = {'type': 'object', 'properties': {'text': {'type': 'string', 'maxLength': 10000}},
                  'required': ['text'], 'additionalProperties': False}

    async def lifecycle(request):
        # The host reconciles active tasks from the registry. Acknowledge control only.
        return {'state': 'success', 'value': {'version': request['version']}}

    async def echo(request):
        return {'state': 'success', 'value': request['arguments']['text']}

    async def count(request, tasks):
        if not request['argument'].strip(): return '用法：/task_example:count <要统计的文字>'
        task = tasks.register('task:task_example:count', {'text': request['argument']},
                              operation_id=request['turn_id'] + ':count', title='字符统计')
        return '字符统计任务已提交：' + task['id']

    async def count_tool(arguments, tasks):
        return tasks.register('task:task_example:count', arguments,
                              operation_id=tasks.operation_id, title='字符统计')

    ctx.provide('task:task_example:count', lambda: ({'parameters': parameters, 'controls': ['pause','resume','cancel','update']}, lifecycle))
    ctx.provide('action:task_example:echo', lambda: ({'description':'返回文字作为动作结果，不发送消息', 'parameters': parameters}, echo))
    ctx.provide('command:task_example:count', lambda: ({'description':'登记一个非定时的字符统计任务'}, count))
    ctx.provide('tool:task_example:count', lambda: (
        ToolSpec('task_example_count','创建后台字符统计任务',parameters,read_only=False),count_tool))

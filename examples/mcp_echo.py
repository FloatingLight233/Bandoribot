"""Offline MCP stdio demo. Never prints diagnostics to stdout."""
import json
import sys


def main():
    sys.stdin.reconfigure(encoding='utf-8')
    sys.stdout.reconfigure(encoding='utf-8')
    for line in sys.stdin:
        message=json.loads(line)
        if 'id' not in message:continue
        method=message.get('method')
        if method=='initialize':
            result={'protocolVersion':'2024-11-05','capabilities':{'tools':{}},'serverInfo':{'name':'bandoribot-echo','version':'1.0'}}
        elif method=='tools/list':
            result={'tools':[{'name':'echo','description':'返回输入文本（本地演示）','inputSchema':{'type':'object','properties':{'text':{'type':'string'}},'required':['text'],'additionalProperties':False}}]}
        elif method=='tools/call':
            result={'content':[{'type':'text','text':message.get('params',{}).get('arguments',{}).get('text','')}]}
        else:
            print(json.dumps({'jsonrpc':'2.0','id':message['id'],'error':{'code':-32601,'message':'Method not found'}}),flush=True)
            continue
        print(json.dumps({'jsonrpc':'2.0','id':message['id'],'result':result},ensure_ascii=False),flush=True)


if __name__=='__main__':main()

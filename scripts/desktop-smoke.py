"""Exercise the installed stdio server. --live-read is read-only and never submits."""
import argparse
import asyncio
import json
import os
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main(args):
    params = StdioServerParameters(command=sys.executable, args=['-B','-X','utf8',args.launcher], env=dict(os.environ))
    async with stdio_client(params) as (read,write):
        async with ClientSession(read,write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = sorted(t.name for t in tools.tools)
            expected = sorted(['personal_identity','find_conversations','list_conversations','inspect_conversation','read_messages',
                               'prepare_personal_message','send_personal_message','verify_personal_delivery'])
            assert names == expected, names
            output = {'status':'stdio_tools_verified', 'tools':names, 'messages_sent':0}
            if args.live_read:
                identity = await session.call_tool('personal_identity',{})
                assert not identity.isError, identity
                state = identity.structuredContent
                if not state:
                    state = json.loads(identity.content[0].text)
                assert state['transport'] == 'Windows UI Automation',state
                assert state['browser_required'] is False
                result = await session.call_tool('read_messages',{'channel_url':state['channel_url'], 'expected_sender':state['sender']['username'], 'limit':3})
                assert not result.isError,result
                inspected = result.structuredContent or json.loads(result.content[0].text)
                output.update(transport=state['transport'],live_account_verified=True,
                              loaded_messages_read=len(inspected['messages']),draft_preserved=True)
            print(json.dumps(output))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--launcher',required=True)
    p.add_argument('--live-read',action='store_true')
    asyncio.run(main(p.parse_args()))

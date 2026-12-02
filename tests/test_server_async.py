import asyncio,json,os,sys,unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
os.environ.update(ELEVENLABS_KEY='test',GROQ_KEY='test',UTTER_TOKEN='test',OPENROUTER_KEY='test')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'server'))
import utter_server as s
import aiohttp
from aiohttp import web

class FakeWS:
    def __init__(self,live=None):self.live=live;self.waiting=asyncio.Event()
    async def recv(self):
        if self.live is not None:
            live,self.live=self.live,None
            return json.dumps({'live':live})
        await self.waiting.wait()

class ServerAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        if s._provider_tasks:await asyncio.gather(*list(s._provider_tasks),return_exceptions=True)
        s._http=None;s._provider_loop=None

    async def test_sixteen_dictations_reach_provider_without_worker_queue(self):
        entered=0;all_entered=asyncio.Event();release=asyncio.Event()
        async def transcribe(*args):
            nonlocal entered
            entered+=1
            if entered==16:all_entered.set()
            await release.wait();return s.Transcript('Please call tomorrow.')
        with patch.object(s,'transcribe',transcribe),patch.object(s,'clean',AsyncMock(return_value='Please call tomorrow.')),patch.object(asyncio,'to_thread',side_effect=AssertionError('HTTP used a worker')):
            tasks=[asyncio.create_task(s.finish_stream(FakeWS(),b'audio','en','openrouter','orrace')) for _ in range(16)]
            try:await asyncio.wait_for(all_entered.wait(),1)
            finally:release.set()
            results=await asyncio.gather(*tasks)
        self.assertTrue(all(r['text']=='Please call tomorrow.' for r in results))
        self.assertTrue(all(r['head_start'] is False for r in results))

    async def test_head_start_and_confidence_preserved(self):
        async def transcribe(*args):await asyncio.sleep(.01);return s.Transcript('Please call tomorrow.')
        cleaner=AsyncMock(return_value='Please call tomorrow.')
        with patch.object(s,'transcribe',transcribe),patch.object(s,'clean',cleaner):
            r=await s.finish_stream(FakeWS('Please call tomorrow.'),b'a','en','openrouter','orrace')
        self.assertTrue(r['head_start']);self.assertEqual(cleaner.await_count,1)
        raw=s.Transcript('Three uncertain words');raw.confidence=.2
        with patch.object(s,'transcribe',AsyncMock(return_value=raw)),patch.object(s,'clean',AsyncMock()) as cleaner:
            r=await s.finish_stream(FakeWS(),b'a','en','openrouter','orrace')
        self.assertEqual(r['error'],'unclear');cleaner.assert_not_awaited()

    async def test_race_returns_first_but_bills_loser_to_original_context(self):
        release=asyncio.Event();charges=[];logs=[]
        async def call(host,method,path,body,headers,timeout):
            if host=='slow':await release.wait()
            return 200,json.dumps({'choices':[{'message':{'content':'Please call tomorrow.'}}],'usage':{'cost':.00001}}).encode()
        racers=tuple((h,h,'/','test',{'model':'m'}) for h in ['fast','slow'])
        s._bill.set(lambda part,cost:charges.append(('original',part,cost)))
        s._dictation.set(('original','id'))
        with patch.object(s,'call',call),patch.object(s.accounts,'log',side_effect=lambda table,user,row:logs.append((user,row))):
            result=await asyncio.wait_for(s._race([],3,racers),1)
            self.assertEqual(result,'Please call tomorrow.');self.assertEqual(len(charges),1)
            s._bill.set(lambda *args:self.fail('loser used different billing context'))
            s._dictation.set(('different','id2'));release.set()
            await asyncio.gather(*list(s._provider_tasks))
        self.assertEqual(len(charges),2);self.assertTrue(all(x[0]=='original' for x in charges))
        self.assertEqual(sorted(row['won'] for _,row in logs),[False,True])
        self.assertTrue(all(user=='original' for user,_ in logs))

    async def test_race_failure_does_not_preempt_success(self):
        async def ask(part,name,*args):
            if name=='bad':raise RuntimeError('unavailable')
            await asyncio.sleep(.01);return 'good'
        with patch.object(s,'_ask',ask):
            result=await s._race([],1,(('bad','','','',{}),('good','','','',{})))
        self.assertEqual(result,'good')

    async def test_stt_fallback_preserves_audio_and_confidence(self):
        calls=[]
        async def call(host,method,path,body,headers,*args):
            calls.append((host,body))
            return (503,b'busy') if host=='openrouter.ai' else (200,b'{"text":"Please call tomorrow."}')
        with patch.object(s,'call',call):result=await s.transcribe(b'original-audio','en','openrouter','ogg')
        self.assertEqual(str(result),'Please call tomorrow.')
        self.assertEqual([h for h,_ in calls],['openrouter.ai','api.groq.com'])
        self.assertTrue(all(b'original-audio' in body for _,body in calls))
        self.assertIsNone(result.confidence)

    async def test_cleanup_fallback_and_raw_preserved(self):
        async def call(host,*args):
            return (503,b'busy') if host=='api.cerebras.ai' else (200,b'{"choices":[{"message":{"content":"Please call tomorrow."}}]}')
        with patch.object(s,'_race',AsyncMock(side_effect=RuntimeError('both unavailable'))),patch.object(s,'call',call):
            self.assertEqual(await s.clean('Please call tomorrow.','orrace'),'Please call tomorrow.')
        with patch.object(s,'call',AsyncMock(side_effect=TimeoutError())):
            self.assertEqual(await s.clean('Please call tomorrow.','groq'),'Please call tomorrow.')

    async def test_devanagari_rule_only_for_devanagari_text(self):
        prompts={}
        async def call(host,method,path,body,headers,*args):
            m=json.loads(body)['messages'];prompts.setdefault(m[1]['content'],m[0]['content'])
            return (200,b'{"choices":[{"message":{"content":"ok"}}]}')
        with patch.object(s,'call',call):
            await s.clean('कल मीटिंग है','groq');await s.clean('Please call tomorrow.','groq')
        hindi,english=prompts['<transcript>\nकल मीटिंग है\n</transcript>'],prompts['<transcript>\nPlease call tomorrow.\n</transcript>']
        self.assertIn(s.DEVANAGARI_RULE,hindi);self.assertEqual(english,s.CLEANUP_PROMPT)
        self.assertTrue(hindi.endswith(s.CLEANUP_PROMPT.rstrip('\n').split('\n')[-1]))

    async def test_transport_actual_async_concurrency_and_keepalive(self):
        arrived=0;all_arrived=asyncio.Event();release=asyncio.Event();peers=set()
        async def handler(req):
            nonlocal arrived
            peers.add(req.transport.get_extra_info('peername'));arrived+=1
            if arrived==16:all_arrived.set()
            await release.wait();return web.Response(body=await req.read(),headers={'x-cost':'7'})
        app=web.Application();app.router.add_post('/',handler);runner=web.AppRunner(app);await runner.setup()
        site=web.TCPSite(runner,'127.0.0.1',0);await site.start()
        port=site._server.sockets[0].getsockname()[1]
        async with aiohttp.ClientSession() as client:
            class Session:
                def request(self,method,url,**kwargs):return client.request(method,f'http://127.0.0.1:{port}/',**kwargs)
            s._http=Session()
            tasks=[asyncio.create_task(s.call('test','POST','/',b'payload',{})) for _ in range(16)]
            try:await asyncio.wait_for(all_arrived.wait(),2)
            finally:release.set()
            self.assertEqual(await asyncio.gather(*tasks),[(200,b'payload')]*16)
            count=len(peers);await s.call('test','POST','/',b'payload',{});self.assertEqual(len(peers),count)
        await runner.cleanup()

    async def test_transport_retries_network_not_http_error(self):
        class Response:
            status=429;headers={}
            async def __aenter__(self):return self
            async def __aexit__(self,*args):return False
            async def read(self):return b'busy'
        class Session:
            def __init__(self):self.count=0
            def request(self,*args,**kwargs):
                self.count+=1
                if self.count==1:raise aiohttp.ServerDisconnectedError()
                return Response()
        s._http=Session()
        self.assertEqual(await s.call('test','POST','/',b'',{}),(429,b'busy'))
        self.assertEqual(s._http.count,2)
        self.assertEqual(await s.call('test','POST','/',b'',{}),(429,b'busy'))
        self.assertEqual(s._http.count,3)

    async def test_transport_timeout_and_cancel_are_bounded(self):
        class Session:
            def __init__(self,error):self.error=error;self.count=0
            def request(self,*args,**kwargs):self.count+=1;raise self.error
        s._http=Session(TimeoutError())
        with self.assertRaises(TimeoutError):await s.call('test','POST','/',b'',{})
        self.assertEqual(s._http.count,2)
        s._http=Session(asyncio.CancelledError())
        with self.assertRaises(asyncio.CancelledError):await s.call('test','POST','/',b'',{})
        self.assertEqual(s._http.count,1)

    async def test_threaded_http_bridge_preserves_context(self):
        s._provider_loop=asyncio.get_running_loop();s._dictation.set(('owner','dictation'))
        async def check():return s._dictation.get()
        value=await asyncio.to_thread(s.sync_provider,check())
        self.assertEqual(value,('owner','dictation'))

    async def test_meeting_cost_headers_and_segments(self):
        words={'words':[{'type':'word','text':'Hello','speaker_id':'speaker','start':0,'end':1}]}
        with patch.object(s,'to_mp3',AsyncMock(return_value=b'mp3')),patch.object(s,'call_response',AsyncMock(return_value=(200,json.dumps(words).encode(),{'x-si-buyer-cost-micro':'12'}))),patch.object(s,'charge') as charge:
            out=await s.meeting_segments(b'ogg','en',True,'openrouter','','')
        self.assertEqual(out,[{'speaker':'Speaker 1','start':0,'end':1,'text':'Hello'}]);charge.assert_called_once_with(.000012,'other')

    async def test_interpreter_and_notes_paths(self):
        with patch.object(s,'hear',AsyncMock(return_value=('Hello world','english'))):
            reply,pcm=await s.interpret(b'a','English','them')
        self.assertTrue(reply['same']);self.assertEqual(pcm,b'')
        with patch.object(s,'call',AsyncMock(return_value=(200,b'{"choices":[{"message":{"content":"Meeting notes"}}]}'))):
            notes,model=await s.meeting_notes('A meeting happened.','en')
        self.assertEqual(notes,'Meeting notes');self.assertEqual(model,s.NOTES_MODEL)

    async def test_websocket_wire_contract_and_auth(self):
        import websockets
        async with websockets.serve(s.stream_handler,'127.0.0.1',0) as server:
            port=server.sockets[0].getsockname()[1]
            url=f'ws://127.0.0.1:{port}/stream?language=en'
            with patch.object(s,'transcribe',AsyncMock(return_value=s.Transcript('Please call tomorrow.'))),patch.object(s,'clean',AsyncMock(return_value='Please call tomorrow.')):
                async with websockets.connect(url,extra_headers={'Authorization':'Bearer test'}) as ws:
                    await ws.send(b'audio');await ws.send('end')
                    reply=json.loads(await asyncio.wait_for(ws.recv(),2))
                self.assertEqual(reply['text'],'Please call tomorrow.')
                self.assertEqual(set(reply),{'text','raw','stt_ms','cleanup_ms','total_ms','head_start','confidence'})
                async with websockets.connect(url) as ws:
                    with self.assertRaises(websockets.ConnectionClosedError) as error:await ws.recv()
                self.assertEqual(error.exception.code,4401)

    async def test_legacy_http_endpoint_uses_async_provider_pipeline(self):
        import threading,urllib.request
        s._provider_loop=asyncio.get_running_loop()
        server=s.ThreadingHTTPServer(('127.0.0.1',0),s.Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        def send():
            req=urllib.request.Request(f'http://127.0.0.1:{server.server_port}/dictate',data=b'audio',headers={'Authorization':'Bearer test'})
            with urllib.request.urlopen(req,timeout=3) as response:return response.status,json.load(response)
        try:
            with patch.object(s,'transcribe',AsyncMock(return_value=s.Transcript('Please call tomorrow.'))),patch.object(s,'clean',AsyncMock(return_value='Please call tomorrow.')):
                status,reply=await asyncio.wait_for(asyncio.to_thread(send),4)
            self.assertEqual(status,200);self.assertEqual(reply['text'],'Please call tomorrow.')
            self.assertEqual(set(reply),{'text','raw','stt_ms','cleanup_ms','total_ms','confidence'})
        finally:
            await asyncio.to_thread(server.shutdown);server.server_close();thread.join(timeout=1)

if __name__=='__main__':unittest.main()

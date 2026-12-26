"""Verify Scene audio timing by decoding a short calibration impulse, without playback."""
from array import array
import json
import os
from pathlib import Path
import subprocess
import tempfile
import wave

cli=Path(os.getenv('DORMER_CLI','build/dormer')).resolve()

def pulse(path,rate,length):
    with wave.open(str(path),'wb') as out:
        out.setparams((1,2,rate,0,'NONE',''))
        samples=array('h',[0]*round(rate*length))
        samples[round(rate*.35)]=27000
        out.writeframes(samples.tobytes())

def inspect(path,offset,codec,frames=60):
    info=json.loads(subprocess.check_output(['ffprobe','-v','error','-show_streams','-of','json',path]))
    by_type={s['codec_type']:s for s in info['streams']}
    video=by_type['video']
    assert video['codec_name']==codec and int(video['nb_frames'])==frames,video
    assert abs(float(video['duration'])-frames/30)<.001,video
    if offset is None:
        assert 'audio' not in by_type
        return
    track=by_type['audio']
    assert track['codec_name']=='aac',track
    pcm=subprocess.check_output(['ffmpeg','-v','error','-threads','2','-i',path,'-map','0:a:0','-ac','1','-ar','48000','-f','s16le','-'],timeout=12)
    samples=array('h',pcm)
    peak=max(range(len(samples)),key=lambda i:abs(samples[i]))
    when=peak/48000+float(track.get('start_time',0))
    expected=.35+offset/1000
    assert abs(samples[peak])>1000 and abs(when-expected)<.005,(when,expected,track)
    assert float(track['duration'])+float(track.get('start_time',0))<=frames/30+.024,track
    print(codec, 'offset', offset, 'ms, decoded peak', round(when*1000,2), 'ms',flush=True)

with tempfile.TemporaryDirectory() as temp, subprocess.Popen([cli,'session'],text=True,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as peer:
    root=Path(temp).resolve()
    def call(tool,fail=False,**args):
        print(json.dumps(dict(name=tool,arguments=args)),file=peer.stdin,flush=True)
        reply=json.loads(peer.stdout.readline())
        assert ('error' in reply)==fail,(tool,str(reply)[:300])
        return reply

    long=root/'long.wav'
    short=root/'short.wav'
    pulse(long,48000,2.75)
    pulse(short,44100,.58)
    call('preview_open',url='about:blank',backend='scene',clock='manual',width=160,height=90)
    call('preview_evaluate',expression="setTimeout(()=>document.body.style.background='black',350)")
    original=call('scene_query')
    for i,(codec,offset,track) in enumerate([('h264',0,long),('hevc',250,short),('h264',-100,long),('h264',None,None)]):
        path=root/(str(i)+'.mp4')
        params=dict(sceneTabId='default',frameCount=60,fps=30,codec=codec,output=str(path))
        if track: params.update(audioPath=str(track),audioOffsetMs=offset)
        result=call('media_transcode',**params)
        assert result['frames']==60 and result['hardware']
        assert call('media_probe',path=str(path))['audioTracks']==int(track is not None)
        inspect(path,offset,codec)
        assert call('scene_query')==original
        call('media_transcode',fail=True,**params)

    # Reject invalid timing, missing audio and attempts to attach an extra
    # track to a file transcode. Never publish a partial MP4.
    invalid=root/'empty.wav'
    invalid.write_text('no audio')
    for more in [dict(audioOffsetMs=90),dict(audioPath=str(invalid)),dict(audioPath='relative.wav'),
                 dict(audioPath=str(short),audioOffsetMs=-600),dict(audioPath=str(long),audioOffsetMs=2000),
                 dict(audioPath=str(root/'3.mp4')),dict(audioPath=str(root/'missing.wav'))]:
        before=set(root.iterdir())
        result=call('media_transcode',fail=True,sceneTabId='default',frameCount=60,fps=30,codec='h264',
                    output=str(root/'broken.mp4'),**more)
        assert before==set(root.iterdir()),result
    call('media_transcode',fail=True,path=str(root/'3.mp4'),audioPath=str(long),codec='h264',output=str(root/'bad.mp4'))
    assert call('scene_query')==original
    surfaces = [call('scene_render',format='iosurface')['iosurfaceId'] for _ in range(15)]
    sheet = root/'surfaces.mp4'
    call('media_transcode',iosurfaceIds=surfaces,fps=30,codec='h264',audioPath=str(long),audioOffsetMs=-100,output=str(sheet))
    inspect(sheet,-100,'h264',frames=15)
    call('media_transcode',fail=True,iosurfaceIds=surfaces,fps=30,codec='h264',output=str(root/'consumed.mp4'))
    call('preview_evaluate',expression="setTimeout(()=>{throw Error('stop')},30)")
    before=set(root.iterdir())
    call('media_transcode',fail=True,sceneTabId='default',frameCount=15,fps=30,codec='h264',audioPath=str(long),output=str(root/'aborted.mp4'))
    assert before==set(root.iterdir())
    assert not call('preview_status')['reloadRequired']
    standalone = root/'page.html'
    standalone.write_text('<body style="background:white">Ready</body>')
    rendered = root/'example.mp4'
    malformed=subprocess.run([cli,'render',standalone,rendered,'--audio',short,'--offset-ms','next'],
                             text=True,capture_output=True,timeout=5)
    assert malformed.returncode==2 and '--offset-ms' in malformed.stderr and not rendered.exists()
    response=subprocess.check_output([cli,'render',standalone,rendered,'--frames','30','--fps','30',
                                      '--width','160','--height','90','--audio',short,'--offset-ms','70'],timeout=30)
    assert json.loads(response)['audioTracks']==1
    inspect(rendered,70,'h264',frames=30)
    assert call('media_probe',path=str(rendered))['width']==320
    call('preview_close')
    peer.stdin.close()
    assert peer.wait(timeout=10)==0
print('Audio sync, silent defaults, private fork, rejection and cleanup passed')

package local.shiyue.vault;

import android.content.Context;
import android.media.MediaPlayer;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import android.view.Gravity;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.widget.FrameLayout;
import android.widget.MediaController;

/** The decoder and its potentially blocking data-source setup stay on a dedicated looper. */
final class RangeVideo extends FrameLayout implements SurfaceHolder.Callback, MediaController.MediaPlayerControl {
    interface Failure { void onError(); }
    private final RangeReader source;
    private final SurfaceView surface;
    private final MediaController controls;
    private final Failure failure;
    private final Handler main=new Handler(Looper.getMainLooper());
    private final HandlerThread thread=new HandlerThread("shiyue-video");
    private final Handler decoder;
    // The decoder thread owns player; UI reads only these snapshots.
    private MediaPlayer player;
    private volatile boolean ready, playing, closed;
    private volatile float wanted;
    private volatile int positionMs, durationMs, audioSession, videoWidth, videoHeight;
    private final Runnable sample=new Runnable(){
        public void run(){
            if(!ready || closed || player==null)return;
            try{playing=player.isPlaying();positionMs=player.getCurrentPosition();}
            catch(IllegalStateException ignored){return;}
            decoder.postDelayed(this,400);
        }
    };
    RangeVideo(Context context,RangeReader source,float initial,Failure failure) {
        super(context);this.source=source;this.wanted=initial;this.failure=failure;
        thread.start();decoder=new Handler(thread.getLooper());
        setBackgroundColor(0xff121816);surface=new SurfaceView(context);
        addView(surface,new LayoutParams(-1,-1,Gravity.CENTER));surface.getHolder().addCallback(this);
        controls=new MediaController(context);controls.setAnchorView(this);controls.setMediaPlayer(this);
        setOnClickListener(new OnClickListener(){public void onClick(View v){if(ready)controls.show();}});
    }
    public void surfaceCreated(SurfaceHolder holder){
        final Surface output=holder.getSurface();
        decoder.post(new Runnable(){public void run(){
            if(closed||!output.isValid())return;
            try{
                if(player!=null){player.setSurface(output);return;}
                player=new MediaPlayer();
                player.setOnPreparedListener(new MediaPlayer.OnPreparedListener(){public void onPrepared(MediaPlayer mp){
                    if(closed)return;
                    durationMs=Math.max(0,mp.getDuration());audioSession=mp.getAudioSessionId();
                    positionMs=Math.round(durationMs*wanted);
                    mp.seekTo(positionMs,MediaPlayer.SEEK_CLOSEST);ready=true;
                    updateSize(mp.getVideoWidth(),mp.getVideoHeight());
                    main.post(new Runnable(){public void run(){if(!closed)controls.show();}});
                    decoder.postDelayed(sample,400);
                }});
                player.setOnVideoSizeChangedListener(new MediaPlayer.OnVideoSizeChangedListener(){
                    public void onVideoSizeChanged(MediaPlayer mp,int w,int h){updateSize(w,h);}
                });
                player.setOnErrorListener(new MediaPlayer.OnErrorListener(){public boolean onError(MediaPlayer mp,int what,int extra){
                    fail();return true;
                }});
                player.setSurface(output);player.setDataSource(source);
                if(!closed)player.prepareAsync();
            }catch(RuntimeException e){fail();}
        }});
    }
    public void surfaceChanged(SurfaceHolder holder,int format,int w,int h){}
    public void surfaceDestroyed(SurfaceHolder holder){
        decoder.post(new Runnable(){public void run(){
            if(player==null || closed)return;
            try{if(ready && player.isPlaying())player.pause();playing=false;player.setSurface(null);}
            catch(IllegalStateException ignored){}
        }});
    }
    private void fail(){ready=false;playing=false;main.post(new Runnable(){public void run(){if(!closed)failure.onError();}});}
    private void updateSize(int w,int h){videoWidth=w;videoHeight=h;main.post(new Runnable(){public void run(){resize();}});}
    @Override protected void onSizeChanged(int w,int h,int oldW,int oldH){super.onSizeChanged(w,h,oldW,oldH);resize();}
    private void resize(){
        int w=videoWidth,h=videoHeight;
        if(closed||w<=0||h<=0||getWidth()==0||getHeight()==0)return;
        float factor=Math.min(getWidth()/(float)w,getHeight()/(float)h);
        surface.setLayoutParams(new LayoutParams(Math.max(1,Math.round(w*factor)),Math.max(1,Math.round(h*factor)),Gravity.CENTER));
    }
    void jump(float fraction){wanted=fraction;if(ready)seekTo(Math.round(durationMs*fraction));}
    float fraction(){return ready&&durationMs>0?positionMs/(float)durationMs:wanted;}
    void dispose(){
        if(closed)return;
        closed=true;ready=false;playing=false;source.close();controls.hide();surface.getHolder().removeCallback(this);
        decoder.removeCallbacksAndMessages(null);
        decoder.post(new Runnable(){public void run(){if(player!=null){player.release();player=null;}thread.quitSafely();}});
    }
    public void start(){decoder.post(new Runnable(){public void run(){
        if(ready && !closed)try{player.start();playing=true;}catch(IllegalStateException e){fail();}
    }});}
    public void pause(){decoder.post(new Runnable(){public void run(){
        if(ready && !closed)try{if(player.isPlaying())player.pause();playing=false;}catch(IllegalStateException ignored){}
    }});}
    public void seekTo(final int ms){
        positionMs=ms;
        decoder.post(new Runnable(){public void run(){
            if(ready&&!closed)try{player.seekTo(ms,MediaPlayer.SEEK_CLOSEST);}catch(IllegalStateException e){fail();}
        }});
    }
    public boolean isPlaying(){return playing;}
    public int getDuration(){return durationMs;}
    public int getCurrentPosition(){return positionMs;}
    public boolean canPause(){return true;}
    public boolean canSeekBackward(){return true;}
    public boolean canSeekForward(){return true;}
    public int getBufferPercentage(){return 0;}
    public int getAudioSessionId(){return audioSession;}
}

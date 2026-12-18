package local.shiyue.vault;

import android.content.Context;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.graphics.pdf.PdfRenderer;
import android.os.Handler;
import android.os.Looper;
import android.os.ParcelFileDescriptor;
import android.os.storage.StorageManager;
import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** PdfRenderer and all page operations stay on a worker because seeking can fetch from the Mac. */
final class StreamPdf {
    interface Delegate {void ready(int count); void drawn(int page,Bitmap image); void failed(String message);}
    private final Handler main=new Handler(Looper.getMainLooper());
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private final RangeReader source;
    private final Delegate delegate;
    private PdfRenderer renderer;
    private volatile boolean closed;
    private volatile int generation;

    StreamPdf(Context context,RangeReader source,Delegate delegate){
        this.source=source;this.delegate=delegate;
        final StorageManager storage=context.getSystemService(StorageManager.class);
        worker.execute(new Runnable(){public void run(){
            ParcelFileDescriptor fd=null;
            try{
                fd=source.pdfDescriptor(storage);
                renderer=new PdfRenderer(fd);
                fd=null; // PdfRenderer now owns the descriptor.
                final int count=renderer.getPageCount();
                if(count<=0)throw new IOException("PDF 没有页面");
                main.post(new Runnable(){public void run(){if(!closed)delegate.ready(count);}});
            }catch(Exception e){fail(e);}
            finally{if(fd!=null)try{fd.close();}catch(IOException ignored){}}
        }});
    }
    void show(final int page,final int width,final int height) {
        if(closed || width<=0 || height<=0)return;
        final int request=++generation;
        worker.execute(new Runnable(){public void run(){
            if(closed||request!=generation||renderer==null)return;
            try(PdfRenderer.Page p=renderer.openPage(page)){
                float factor=Math.min(width/(float)p.getWidth(),height/(float)p.getHeight());
                factor=Math.min(factor,(float)Math.sqrt(4_000_000d/((double)p.getWidth()*p.getHeight())));
                final Bitmap image=Bitmap.createBitmap(Math.max(1,Math.round(p.getWidth()*factor)),
                        Math.max(1,Math.round(p.getHeight()*factor)),Bitmap.Config.ARGB_8888);
                image.eraseColor(Color.WHITE);p.render(image,null,null,PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);
                main.post(new Runnable(){public void run(){
                    if(closed||request!=generation)image.recycle();else delegate.drawn(page,image);
                }});
            }catch(Exception e){if(request==generation) fail(e);}
        }});
    }
    private void fail(Exception error){
        final String msg=error.getMessage()==null?"无法读取 PDF 页面":error.getMessage();
        main.post(new Runnable(){public void run(){if(!closed)delegate.failed(msg);}});
    }
    void close(){
        if(closed)return;
        closed=true;source.close();
        worker.execute(new Runnable(){public void run(){if(renderer!=null)renderer.close();}});
        worker.shutdown();
    }
}

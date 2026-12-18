package local.shiyue.vault;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.ProgressDialog;
import android.content.DialogInterface;
import android.net.Uri;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

final class ComputerUpload {
    private ComputerUpload() {}

    static void start(final Activity activity, final List<Uri> files, final Runnable refresh) {
        if (files.isEmpty()) return;
        final ArrayList<Uri> items=new ArrayList<>(files);
        final ProgressDialog dialog=new ProgressDialog(activity);
        final AtomicBoolean stop=new AtomicBoolean(false);
        dialog.setTitle("上传到电脑");
        dialog.setMessage("正在核对接收权限…");
        dialog.setProgressStyle(ProgressDialog.STYLE_HORIZONTAL);
        dialog.setMax(100);
        dialog.setIndeterminate(true);
        dialog.setCancelable(true);
        dialog.setCanceledOnTouchOutside(false);
        dialog.setButton(DialogInterface.BUTTON_NEGATIVE,"取消",new DialogInterface.OnClickListener(){
            public void onClick(DialogInterface d,int which){stop.set(true);}
        });
        dialog.setOnCancelListener(new DialogInterface.OnCancelListener(){
            public void onCancel(DialogInterface d){stop.set(true);}
        });
        dialog.show();
        new Thread(new Runnable() {
            public void run() {
                int sent=0; String text="",title="上传完成";
                final MacClient client=new MacClient(activity.getApplicationContext());
                try {
                    if (!client.paired() || !client.list("","","",0).canUpload)
                        throw new java.io.IOException("电脑未开启「允许上传」，请在 Mac 共享设置中开启。");
                    for (Uri uri:items) {
                        final int index=sent+1;
                        Pack.Progress progress=new Pack.Progress() {
                            long last;
                            public boolean cancelled(){return stop.get() || activity.isDestroyed() || activity.isFinishing();}
                            public void step(final int done,final int total,final String label) {
                                long now=android.os.SystemClock.uptimeMillis();
                                if (cancelled() || now-last<150 && done!=total) return;
                                last=now;
                                activity.runOnUiThread(new Runnable(){public void run(){
                                    if (cancelled() || !dialog.isShowing()) return;
                                    dialog.setMessage(index+" / "+items.size()+"  "+label);
                                    dialog.setIndeterminate(total<=0);
                                    if (total>0) dialog.setProgress((int)Math.min(100,100L*done/total));
                                }});
                            }
                        };
                        if(progress.cancelled())throw new java.io.InterruptedIOException("上传已取消");
                        text=client.upload(uri,progress);
                        sent++;
                    }
                    if (items.size()>1) text="已上传 "+sent+" 份资料。";
                } catch (Exception e) {
                    title=stop.get()?"上传已取消":"上传未完成";
                    text=(sent>0?"已上传 "+sent+" 份。\n":"")+(e.getMessage()==null?"请检查电脑连接。":e.getMessage());
                }
                final String result=text,heading=title;
                activity.runOnUiThread(new Runnable(){public void run(){
                    if (activity.isDestroyed() || activity.isFinishing())return;
                    if (dialog.isShowing()) dialog.dismiss();
                    new AlertDialog.Builder(activity).setTitle(heading).setMessage(result).setPositiveButton("知道了",null).show();
                    if (refresh!=null) refresh.run();
                }});
            }
        },"shiyue-upload").start();
    }
}

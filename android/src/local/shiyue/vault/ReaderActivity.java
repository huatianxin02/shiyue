package local.shiyue.vault;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Color;
import android.graphics.pdf.PdfRenderer;
import android.os.Bundle;
import android.os.Build;
import android.text.Layout;
import android.os.ParcelFileDescriptor;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.MediaController;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.VideoView;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.Charset;
import java.nio.charset.CodingErrorAction;
import java.util.Locale;

/**
 * Reading view. Everything is rendered from the verified copy inside the app, so a
 * file that opened here is exactly the file that was packed on the Mac.
 */
public final class ReaderActivity extends Activity {

    private static final int MAX_TEXT = 2 * 1024 * 1024;

    private Pack.Record record;
    private File file;
    private boolean remote, streaming, offline, loadingFull, touched;
    private MacClient client;
    private StreamPdf streamPdf;
    private RangeVideo rangeVideo;
    private VideoView fileVideo;
    private ReadingSync sync;
    private double wantedProgress, lastProgress;
    private long lastPoll;
    private final android.os.Handler main = new android.os.Handler(android.os.Looper.getMainLooper());
    private final Runnable tick = new Runnable() {
        public void run() {
            captureProgress();
            long now=android.os.SystemClock.elapsedRealtime();
            if(sync!=null && now-lastPoll>=30_000){lastPoll=now;sync.sync();}
            main.postDelayed(this,5000);
        }
    };
    private boolean handedOff;
    static final int SAVE_REMOTE_DOCUMENT = 5271;


    private FrameLayout stage;
    private LinearLayout pager;
    private TextView pageLabel;

    private ScrollView textScroll;
    private TextView textBody;
    private int textAnchor;
    private HtmlPage htmlPage;
    private float htmlPosition;
    private PdfRenderer renderer;
    private ParcelFileDescriptor descriptor;
    private int page;
    private int pageCount;

    static void open(Activity activity, String id) {
        Intent intent = new Intent(activity, ReaderActivity.class);
        intent.putExtra("id", id);
        activity.startActivity(intent);
    }

    static boolean streamable(Pack.Record r) {
        if (r == null || r.name == null) return false;
        String name = r.name.toLowerCase(Locale.ROOT);
        return name.endsWith(".pdf") || "video".equals(r.kind)
                || OpenWith.mimeOf(name).startsWith("video/");
    }

    private static Intent remoteIntent(Activity activity, Pack.Record r) {
        Intent intent = new Intent(activity, ReaderActivity.class);
        intent.putExtra("remoteName",r.name); intent.putExtra("remoteId",r.id);
        intent.putExtra("remoteSha",r.sha); intent.putExtra("remoteSize",r.size);
        intent.putExtra("remoteKind",r.kind); intent.putExtra("remoteStarred",r.starred);
        return intent;
    }

    static void openStream(Activity activity, Pack.Record r) {
        if (!streamable(r) || !validRemote(r)) {
            android.widget.Toast.makeText(activity,"文件信息已变化，请刷新电脑资料库",1).show(); return;
        }
        activity.startActivity(remoteIntent(activity,r).putExtra("stream",true));
    }

    static void openOffline(final Activity activity, final Pack.Record r, final File file) {
        if (!validRemote(r) || file == null) return;
        // Use a distinct disposable alias so existing read-only handoff never exposes the offline folder.
        new Thread(new Runnable(){public void run(){
            File output=null;
            try {
                File expected=OfflineStore.resolve(activity,r);
                if(expected==null || !expected.getCanonicalFile().equals(file.getCanonicalFile()) || expected.length()!=r.size)
                    throw new java.io.IOException("离线副本已移除，请重新保存");
                File dir=new File(activity.getCacheDir(),"computer");
                if(!dir.isDirectory()&&!dir.mkdirs()&&!dir.isDirectory())throw new java.io.IOException("临时空间不可用");
                output=new File(dir,java.util.UUID.randomUUID().toString()+".bin");
                try {java.nio.file.Files.createLink(output.toPath(),expected.toPath());}
                catch(java.io.IOException | UnsupportedOperationException noLink){
                    java.nio.file.Files.copy(expected.toPath(),output.toPath());
                }
                final File ready=output;
                activity.runOnUiThread(new Runnable(){public void run(){
                    if(activity.isFinishing()||activity.isDestroyed()){ ready.delete();return; }
                    openRemoteFile(activity,r,ready,true);
                }});
            } catch(final Exception e){
                if(output!=null)output.delete();
                activity.runOnUiThread(new Runnable(){public void run(){
                    android.widget.Toast.makeText(activity,"离线副本无法打开："+e.getMessage(),1).show();
                }});
            }
        }},"shiyue-offline-open").start();
    }

    private static boolean validRemote(Pack.Record record) {
        return record!=null && RemoteFiles.validName(record.name) && record.id!=null
                && record.id.matches("[0-9a-f]{32}") && record.sha!=null
                && record.sha.matches("[a-f0-9]{64}") && record.size>=0;
    }

    static void openRemote(Activity activity, Pack.Record record, File source) {
        openRemoteFile(activity,record,source,false);
    }

    private static void openRemoteFile(Activity activity, Pack.Record record, File source, boolean offline) {
        File cached = source == null ? null : RemoteFiles.resolve(activity, source.getName());
        boolean valid = false;
        try {
            valid = cached != null && source.getCanonicalFile().equals(cached);
        } catch (java.io.IOException ignored) {}
        if (!valid || record == null || !RemoteFiles.validName(record.name)
                || record.sha == null || !record.sha.matches("[a-f0-9]{64}")
                || record.size != cached.length()) {
            if (valid) cached.delete();
            android.widget.Toast.makeText(activity, "电脑文件暂不可用，请重新打开", android.widget.Toast.LENGTH_LONG).show();
            return;
        }
        Intent intent = remoteIntent(activity,record);
        intent.putExtra("remoteFile", cached.getName());
        intent.putExtra("offline",offline);
        try {
            activity.startActivity(intent);
        } catch (RuntimeException error) {
            cached.delete();
            android.widget.Toast.makeText(activity, "无法打开阅读器", android.widget.Toast.LENGTH_LONG).show();
        }
    }

    void noteExternalHandoff() {
        if (remote) {
            handedOff = true;
            getIntent().putExtra("handedOff", true);
            file.setLastModified(System.currentTimeMillis());
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        Intent request = getIntent();
        streaming = request.getBooleanExtra("stream",false);
        offline = request.getBooleanExtra("offline",false);
        remote = streaming || request.hasExtra("remoteFile");
        if (remote) {
            file = streaming ? null : RemoteFiles.resolve(this, request.getStringExtra("remoteFile"));
            record = new Pack.Record();
            record.id = request.getStringExtra("remoteId");
            record.starred = request.getIntExtra("remoteStarred",0);
            record.name = request.getStringExtra("remoteName");
            record.sha = request.getStringExtra("remoteSha");
            record.size = request.getLongExtra("remoteSize", -1L);
            record.kind = Library.normalizeKind(request.getStringExtra("remoteKind"));
            if ((!streaming && (file == null || file.length() != record.size))
                    || !RemoteFiles.validName(record.name) || record.sha == null || !record.sha.matches("[a-f0-9]{64}")
                    || streaming && (!validRemote(record) || !streamable(record))) {
                android.widget.Toast.makeText(this, "临时文件已失效，请从电脑资料库重新打开", android.widget.Toast.LENGTH_LONG).show();
                finish();
                return;
            }
            handedOff = request.getBooleanExtra("handedOff", false)
                    || (savedInstanceState != null && savedInstanceState.getBoolean("handedOff"));
            if (file != null) RemoteFiles.opened(file);
            RemoteFiles.prune(this);
            client = new MacClient(this);
            if(validRemote(record)) {
                sync=new ReadingSync(this,record,new ReadingSync.Observer(){
                    public void update(org.json.JSONObject state,String status){
                        if(isDestroyed() || isFinishing())return;
                        double remoteValue=state.optDouble("progress",0d);
                        double visible=position();
                        boolean atLastPosition=Double.isNaN(visible) || Math.abs(visible-lastProgress)<0.00001;
                        if(state.optBoolean("hasProgress",false) && (!touched || atLastPosition)
                                && Math.abs(remoteValue-lastProgress)>0.000001) jump(remoteValue);
                    }
                });
                wantedProgress=lastProgress=sync.current().optDouble("progress",0d);
            }
        } else {
            Library library = new Library(this);
            try {
                record = library.get(request.getStringExtra("id"));
            } finally {
                library.close();
            }
            if (record == null) {
                finish();
                return;
            }
            file = Library.objectFile(this, record.sha);
        }
        if (savedInstanceState != null) {
            textAnchor = savedInstanceState.getInt("textAnchor");
            htmlPosition = savedInstanceState.getFloat("htmlPosition");
            page = savedInstanceState.getInt("remotePage");
            wantedProgress=lastProgress=savedInstanceState.getDouble("crossPosition",wantedProgress);
        }
        setContentView(buildUi());
        if (Build.VERSION.SDK_INT >= 30) {
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                int light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                        | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                controller.setSystemBarsAppearance(light, light);
            }
        }
        if(streaming) renderStream(); else render();
    }

    @Override protected void onResume() {
        super.onResume();
        if(sync!=null){lastPoll=android.os.SystemClock.elapsedRealtime();sync.sync();main.removeCallbacks(tick);main.postDelayed(tick,5000);}
    }

    @Override protected void onPause() {
        main.removeCallbacks(tick);captureProgress();
        if(rangeVideo!=null)rangeVideo.pause();
        super.onPause();
    }

    @Override public boolean dispatchTouchEvent(android.view.MotionEvent event) {
        if(event.getActionMasked()==android.view.MotionEvent.ACTION_DOWN)touched=true;
        return super.dispatchTouchEvent(event);
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        if (remote) {
            out.putBoolean("handedOff", handedOff);
            out.putInt("remotePage", page);
            double pos=position();out.putDouble("crossPosition",Double.isNaN(pos)?wantedProgress:pos);
        }
        if (textBody != null && textBody.getLayout() != null && textAnchor == 0) {
            Layout layout = textBody.getLayout();
            int line = layout.getLineForVertical(textScroll.getScrollY());
            out.putInt("textAnchor", layout.getLineStart(line));
        } else {
            out.putInt("textAnchor", textAnchor);
        }
        if (htmlPage != null) out.putFloat("htmlPosition", htmlPage.position());
    }

    @Override
    protected void onDestroy() {
        main.removeCallbacks(tick);
        if(sync!=null)sync.detach();
        if(streamPdf!=null)streamPdf.close();
        if(rangeVideo!=null)rangeVideo.dispose();
        closePdf();
        if (htmlPage != null) {
            if (htmlPage.getParent() instanceof ViewGroup) {
                ((ViewGroup) htmlPage.getParent()).removeView(htmlPage);
            }
            htmlPage.destroy();
        }
        if (remote && file != null) RemoteFiles.closed(file, isFinishing() && !handedOff);
        super.onDestroy();
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == SAVE_REMOTE_DOCUMENT && resultCode == RESULT_OK && data != null
                && data.getData() != null && remote && file != null) {
            OpenWith.saveRemoteDocument(this, file, data.getData());
        }
    }

    private View buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFFFFFFFF);
        if (Build.VERSION.SDK_INT >= 30) {
            getWindow().setDecorFitsSystemWindows(false);
            root.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
                @Override public WindowInsets onApplyWindowInsets(View v, WindowInsets insets) {
                    android.graphics.Insets bars = insets.getInsets(
                            WindowInsets.Type.systemBars() | WindowInsets.Type.displayCutout());
                    v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
                    return insets;
                }
            });
        } else {
            root.setFitsSystemWindows(true);
        }

        LinearLayout header = new LinearLayout(this);
        header.setOrientation(LinearLayout.HORIZONTAL);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setBackgroundColor(Ui.PAPER);
        header.setPadding(Ui.dp(this, 10), Ui.dp(this, 12), Ui.dp(this, 16), Ui.dp(this, 12));

        TextView back = Ui.iconButton(this, "back", "返回资料库");
        back.setGravity(Gravity.CENTER);
        back.setPadding(Ui.dp(this, 10), 0, Ui.dp(this, 10), Ui.dp(this, 4));
        back.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { finish(); }
        });
        header.addView(back);

        LinearLayout titles = new LinearLayout(this);
        titles.setOrientation(LinearLayout.VERTICAL);
        header.addView(titles, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView title = Ui.text(this, record.name, 15f, Ui.INK);
        title.setSingleLine(true);
        title.setEllipsize(TextUtils.TruncateAt.MIDDLE);
        titles.addView(title);

        String meta = (offline ? "离线副本 · " : remote ? "电脑资料库 · " : "") + FileAdapter.kindLabel(record.kind) + " · " + FileAdapter.readableSize(record.size)
                + (record.shelves.isEmpty() ? "" : " · " + join(record.shelves));
        TextView sub = Ui.text(this, meta, 11f, Ui.MUTED);
        sub.setSingleLine(true);
        sub.setEllipsize(TextUtils.TruncateAt.END);
        LinearLayout.LayoutParams subParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        subParams.topMargin = Ui.dp(this, 2);
        titles.addView(sub, subParams);

        // Every format has at least one sensible "open elsewhere" answer, so this
        // stays visible rather than hiding inside a menu.
        if(sync!=null){
            TextView reading=Ui.text(this,"阅读记录",13f,Ui.TEAL);
            reading.setGravity(Gravity.CENTER);reading.setMinHeight(Ui.dp(this,44));
            reading.setPadding(Ui.dp(this,9),0,Ui.dp(this,9),0);
            reading.setOnClickListener(new View.OnClickListener(){public void onClick(View v){readingMenu();}});
            header.addView(reading);
        }
        TextView openWith = Ui.text(this, streaming ? "完整打开" : "打开方式", 12.5f, Ui.TEAL);
        openWith.setGravity(Gravity.CENTER);
        openWith.setPadding(Ui.dp(this, 12), Ui.dp(this, 7), Ui.dp(this, 12), Ui.dp(this, 7));
        openWith.setBackground(Ui.round(this, Ui.SOFT, 8));
        openWith.setMinHeight(Ui.dp(this, 44));
        openWith.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                if(streaming) downloadCompleteCopy();else OpenWith.show(ReaderActivity.this, record, true, remote ? file : null);
            }
        });
        header.addView(openWith);

        root.addView(header);

        stage = new FrameLayout(this);
        stage.setBackgroundColor(Ui.PAPER);
        root.addView(stage, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        pager = new LinearLayout(this);
        pager.setOrientation(LinearLayout.HORIZONTAL);
        pager.setGravity(Gravity.CENTER_VERTICAL);
        pager.setBackgroundColor(Ui.PAPER);
        pager.setPadding(Ui.dp(this, 18), Ui.dp(this, 10), Ui.dp(this, 18), Ui.dp(this, 10));
        pager.setVisibility(View.GONE);

        TextView prev = Ui.text(this, "上一页", 13f, Ui.TEAL);
        prev.setMinHeight(Ui.dp(this, 44));
        prev.setGravity(Gravity.CENTER);
        prev.setPadding(Ui.dp(this, 12), Ui.dp(this, 6), Ui.dp(this, 12), Ui.dp(this, 6));
        prev.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { showPage(page - 1); }
        });
        pager.addView(prev);

        pageLabel = Ui.text(this, "", 12f, Ui.MUTED);
        pageLabel.setGravity(Gravity.CENTER);
        pager.addView(pageLabel, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f));

        TextView next = Ui.text(this, "下一页", 13f, Ui.TEAL);
        next.setMinHeight(Ui.dp(this, 44));
        next.setGravity(Gravity.CENTER);
        next.setPadding(Ui.dp(this, 12), Ui.dp(this, 6), Ui.dp(this, 12), Ui.dp(this, 6));
        next.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { showPage(page + 1); }
        });
        pager.addView(next);

        root.addView(pager);
        return root;
    }

    private static String join(java.util.List<String> values) {
        StringBuilder text = new StringBuilder();
        for (String value : values) {
            if (text.length() > 0) text.append(" / ");
            text.append(value);
        }
        return text.toString();
    }

    private void render() {
        if (!file.isFile()) {
            notice("文件内容不在本机，请重新导入资料包");
            return;
        }
        String name = record.name.toLowerCase(Locale.ROOT);
        if (name.endsWith(".png") || name.endsWith(".jpg") || name.endsWith(".jpeg")
                || name.endsWith(".gif") || name.endsWith(".webp") || name.endsWith(".bmp")) {
            showImage();
        } else if (name.endsWith(".mp4") || name.endsWith(".mov") || name.endsWith(".m4v")
                || name.endsWith(".webm") || name.endsWith(".3gp") || name.endsWith(".mkv")) {
            showVideo();
        } else if (name.endsWith(".pdf")) {
            showPdf();
        } else if (name.endsWith(".html") || name.endsWith(".htm")) {
            showHtml();
        } else if (Docx.isDocx(name)) {
            showDocx();
        } else if (isTextLike(name)) {
            showText();
        } else {
            unsupported();
        }
    }

    void message(String text) {
        android.widget.Toast.makeText(this,text,android.widget.Toast.LENGTH_SHORT).show();
    }
    private void readingMenu() { captureProgress();new ReadingMarks(this,sync).show(); }
    void restorePositionFromState() { jump(sync.current().optDouble("progress")); }
    void seekMark(double progress) {
        jump(progress);
        if(sync!=null)sync.edit("progress",wantedProgress);
    }
    double markPosition(){double p=position();return Double.isNaN(p)?wantedProgress:bounded(p);}
    private static double bounded(double p){return Double.isNaN(p)?0:Math.max(0,Math.min(1,p));}
    private double position(){
        if(pageCount>0)return pageCount>1?page/(double)(pageCount-1):0;
        if(rangeVideo!=null)return rangeVideo.fraction();
        if(fileVideo!=null && fileVideo.getDuration()>0)return fileVideo.getCurrentPosition()/(double)fileVideo.getDuration();
        if(textBody!=null && textBody.getLayout()!=null){
            if(textAnchor>0 || textBody.length()==0)return wantedProgress;
            if(textScroll.getScrollY()>0 && !textScroll.canScrollVertically(1))return 1;
            Layout layout=textBody.getLayout();
            return layout.getLineStart(layout.getLineForVertical(textScroll.getScrollY()))/(double)textBody.length();
        }
        if(htmlPage!=null)return htmlPage.position();
        return Double.NaN;
    }
    private void captureProgress(){
        if(sync==null || (!touched && !(rangeVideo!=null&&rangeVideo.isPlaying()) && !(fileVideo!=null&&fileVideo.isPlaying())))return;
        double p=position();if(Double.isNaN(p))return;p=bounded(p);
        if(Math.abs(lastProgress-p)>0.00001){lastProgress=wantedProgress=p;sync.edit("progress",p);}
    }
    private void jump(double value) {
        double progress=bounded(value);lastProgress=wantedProgress=progress;
        if(pageCount>0)showPage((int)Math.round((pageCount-1)*progress));
        if(rangeVideo!=null)rangeVideo.jump((float)progress);
        if(fileVideo!=null && fileVideo.getDuration()>0)fileVideo.seekTo((int)Math.round(fileVideo.getDuration()*progress));
        if(textBody!=null && textBody.getLayout()!=null){
            Layout layout=textBody.getLayout();
            textScroll.scrollTo(0,layout.getLineTop(layout.getLineForOffset((int)Math.round(progress*textBody.length()))));
        }
        if(htmlPage!=null){
            htmlPosition=(float)progress;
            if(htmlPage.scrollRange()>0){htmlPage.scrollTo(0,Math.round(htmlPage.scrollRange()*htmlPosition));htmlPosition=0;}
            else htmlPage.invalidate();
        }
    }

    private void renderStream() {
        final RangeReader input=new RangeReader(record.size,new RangeReader.Fetch(){
            public byte[] read(long offset,int count) throws java.io.IOException {return client.range(record,offset,count);}
        });
        if(record.name.toLowerCase(Locale.ROOT).endsWith(".pdf")){
            notice("正在读取 PDF…");
            streamPdf=new StreamPdf(this,input,new StreamPdf.Delegate(){
                public void ready(int count){
                    if(isFinishing() || isDestroyed())return;
                    pageCount=count;pager.setVisibility(View.VISIBLE);
                    showPage((int)Math.round(wantedProgress*Math.max(0,count-1)));
                }
                public void drawn(int number,Bitmap image){
                    stage.removeAllViews();ImageView view=new ImageView(ReaderActivity.this);
                    view.setScaleType(ImageView.ScaleType.FIT_CENTER); view.setImageBitmap(image);
                    stage.addView(view,new FrameLayout.LayoutParams(-1,-1));pageLabel.setText((number+1)+" / "+pageCount);
                }
                public void failed(String detail){streamError("PDF 分段读取失败",detail);}
            });
            stage.addOnLayoutChangeListener(new View.OnLayoutChangeListener(){
                public void onLayoutChange(View v,int l,int t,int r,int b,int ol,int ot,int or,int ob){
                    if(pageCount>0 && (r-l!=or-ol || b-t!=ob-ot))showPage(page);
                }
            });
        }else{
            rangeVideo=new RangeVideo(this,input,(float)wantedProgress,new RangeVideo.Failure(){
                public void onError(){streamError("视频分段播放失败","请检查连接或选择完整打开。");}
            });
            stage.addView(rangeVideo,new FrameLayout.LayoutParams(-1,-1));
        }
    }
    private void streamError(String title,String detail){
        if(isFinishing()||isDestroyed())return;
        if(streamPdf!=null){streamPdf.close();streamPdf=null;}
        if(rangeVideo!=null){rangeVideo.dispose();rangeVideo=null;}
        pageCount=0;pager.setVisibility(View.GONE);
        notice(title+"\n"+detail+"\n\n可返回重试，或点「完整打开」下载后查看。");
    }
    private void downloadCompleteCopy(){
        if(loadingFull)return;
        new android.app.AlertDialog.Builder(this).setTitle("完整打开")
            .setMessage("下载完整文件（"+FileAdapter.readableSize(record.size)+"）后，可在其他应用打开或存到下载目录。")
            .setNegativeButton("取消",null).setPositiveButton("下载",new android.content.DialogInterface.OnClickListener(){
                public void onClick(android.content.DialogInterface d,int w){fetchComplete();}
            }).show();
    }
    private void fetchComplete(){
        if(loadingFull)return;
        loadingFull=true;message("正在下载完整文件");
        new Thread(new Runnable(){public void run(){
            try{
                final File ready=client.fetch(record,new Pack.Progress(){
                    public void step(int done,int total,String label){}
                    public boolean cancelled(){return isDestroyed()||isFinishing()||Thread.currentThread().isInterrupted();}
                });
                main.post(new Runnable(){public void run(){
                    loadingFull=false;
                    if(isDestroyed()||isFinishing()){ready.delete();return;}
                    openRemote(ReaderActivity.this,record,ready);finish();
                }});
            }catch(final Exception e){main.post(new Runnable(){public void run(){
                loadingFull=false;if(!isDestroyed()&&!isFinishing())message("完整下载失败："+e.getMessage());
            }});}
        }},"shiyue-full-open").start();
    }

    private static boolean isTextLike(String name) {
        String[] extensions = {".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".xml", ".yml",
                ".yaml", ".log", ".ini", ".conf", ".css", ".js", ".ts", ".py", ".java", ".kt",
                ".sh", ".sql", ".srt", ".vtt", ".svg"};
        for (String extension : extensions) if (name.endsWith(extension)) return true;
        return false;
    }

    // --------------------------------------------------------------- images

    private void showImage() {
        ImageView view = new ImageView(this);
        view.setScaleType(ImageView.ScaleType.FIT_CENTER);
        view.setBackgroundColor(0xFFF2F4F3);
        Bitmap bitmap = decode(file);
        if (bitmap == null) {
            notice("这张图片无法解码");
            return;
        }
        view.setImageBitmap(bitmap);
        stage.addView(view, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    private Bitmap decode(File source) {
        BitmapFactory.Options bounds = new BitmapFactory.Options();
        bounds.inJustDecodeBounds = true;
        BitmapFactory.decodeFile(source.getAbsolutePath(), bounds);
        if (bounds.outWidth <= 0 || bounds.outHeight <= 0) return null;

        int screen = getResources().getDisplayMetrics().widthPixels;
        int sample = 1;
        while (bounds.outWidth / (sample * 2) >= screen) sample *= 2;

        BitmapFactory.Options options = new BitmapFactory.Options();
        options.inSampleSize = sample;
        options.inPreferredConfig = Bitmap.Config.ARGB_8888;
        try {
            return Thumbs.orient(source,BitmapFactory.decodeFile(source.getAbsolutePath(), options));
        } catch (OutOfMemoryError e) {
            options.inSampleSize = sample * 2;
            try{return Thumbs.orient(source,BitmapFactory.decodeFile(source.getAbsolutePath(), options));}catch(OutOfMemoryError stillTooLarge){return null;}
        }
    }

    // ---------------------------------------------------------------- video

    private void showVideo() {
        final VideoView view = new VideoView(this);
        fileVideo=view;
        view.setBackgroundColor(0xFF101615);
        MediaController controller = new MediaController(this);
        controller.setAnchorView(view);
        view.setMediaController(controller);
        view.setVideoPath(file.getAbsolutePath());
        view.setOnPreparedListener(new android.media.MediaPlayer.OnPreparedListener() {
            public void onPrepared(android.media.MediaPlayer player) {
                // Show the first frame instead of a black rectangle.
                view.seekTo(Math.max(1,(int)Math.round(wantedProgress*Math.max(0,view.getDuration()))));
            }
        });
        view.setOnErrorListener(new android.media.MediaPlayer.OnErrorListener() {
            public boolean onError(android.media.MediaPlayer player, int what, int extra) {
                notice("当前设备无法播放这段视频。可以选择其他应用打开。");
                return true;
            }
        });
        stage.addView(view, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    // ------------------------------------------------------------------ pdf

    private void showPdf() {
        try {
            descriptor = ParcelFileDescriptor.open(file, ParcelFileDescriptor.MODE_READ_ONLY);
            renderer = new PdfRenderer(descriptor);
            pageCount = renderer.getPageCount();
            if (pageCount <= 0) {
                notice("这个 PDF 没有页面");
                return;
            }
            pager.setVisibility(View.VISIBLE);
            if (!remote) page = getSharedPreferences("reading", MODE_PRIVATE).getInt(record.sha, 0);
            else if(sync!=null) page=(int)Math.round(wantedProgress*Math.max(0,pageCount-1));
            stage.addOnLayoutChangeListener(new View.OnLayoutChangeListener() {
                @Override public void onLayoutChange(View v, int l, int t, int r, int b,
                        int oldL, int oldT, int oldR, int oldB) {
                    if (r - l == oldR - oldL && b - t == oldB - oldT) return;
                    stage.post(new Runnable() {
                        @Override public void run() {
                            if (renderer != null && stage.getWidth() > 0 && stage.getHeight() > 0)
                                showPage(page);
                        }
                    });
                }
            });
        } catch (Exception e) {
            notice("无法打开这个 PDF：" + e.getMessage());
        }
    }

    private void showPage(int index) {
        if (streamPdf!=null && pageCount>0) {
            page=Math.max(0,Math.min(index,pageCount-1));
            streamPdf.show(page, stage.getWidth(),stage.getHeight());
            pageLabel.setText((page+1)+" / "+pageCount);
            return;
        }
        if (renderer == null) return;
        page = Math.max(0, Math.min(index, pageCount - 1));
        if (!remote) getSharedPreferences("reading",MODE_PRIVATE).edit().putInt(record.sha,page).apply();
        try (PdfRenderer.Page current = renderer.openPage(page)) {
            float scale = Math.min(stage.getWidth() / (float) current.getWidth(),
                    stage.getHeight() / (float) current.getHeight());
            double pixels = (double) current.getWidth() * current.getHeight();
            scale = Math.min(scale, (float) Math.sqrt(4_000_000d / pixels));
            int width = Math.max(1, Math.round(current.getWidth() * scale));
            int height = Math.max(1, Math.round(current.getHeight() * scale));
            Bitmap bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
            bitmap.eraseColor(Color.WHITE);
            current.render(bitmap, null, null, PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY);

            stage.removeAllViews();
            ImageView view = new ImageView(this);
            view.setImageBitmap(bitmap);
            view.setScaleType(ImageView.ScaleType.FIT_CENTER);
            view.setBackgroundColor(0xFFF2F4F3);
            stage.addView(view, new FrameLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
            pageLabel.setText((page + 1) + " / " + pageCount);
        } catch (Exception e) {
            notice("这一页无法显示：" + e.getMessage());
        }
    }

    private void closePdf() {
        if (renderer != null) {
            renderer.close();
            renderer = null;
        }
        if (descriptor != null) {
            try {
                descriptor.close();
            } catch (Exception ignored) {
            }
            descriptor = null;
        }
    }

    // ----------------------------------------------------------------- text

    private void showText() {
        String text = readText();
        if (text == null) {
            notice("这个文件看起来不是文本，或体积过大");
            return;
        }
        String name = record.name.toLowerCase(Locale.ROOT);
        boolean prose = name.endsWith(".txt") || name.endsWith(".md") || name.endsWith(".markdown");
        showPlain(text, !prose, null);
    }

    /**
     * A .docx has no renderer in the framework, but its words do not need one:
     * extracting word/document.xml keeps the document readable offline, and the
     * layout stays the office app's job.
     */
    private void showDocx() {
        String text = Docx.text(file, MAX_TEXT);
        if (text == null) {
            unsupported();
            return;
        }
        showPlain(text, false, "Word 文档 · 纯文字预览");
    }

    private void showPlain(String text, boolean monospace, String banner) {
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);

        if (banner != null) {
            TextView note = Ui.text(this, banner, 11.5f, 0xFF6C817B);
            note.setBackgroundColor(0xFFF1F5F4);
            note.setPadding(Ui.dp(this, 18), Ui.dp(this, 8), Ui.dp(this, 18), Ui.dp(this, 8));
            column.addView(note);
        }

        ScrollView scroll = new ScrollView(this);
        textScroll = scroll;
        scroll.setPadding(Ui.dp(this, 18), Ui.dp(this, 16), Ui.dp(this, 18), Ui.dp(this, 28));
        TextView view = new TextView(this);
        textBody = view;
        view.setText(text);
        view.setTextSize(TypedValue.COMPLEX_UNIT_SP, monospace ? 14f : 17f);
        view.setTextColor(0xFF22302C);
        if (monospace) view.setTypeface(android.graphics.Typeface.MONOSPACE);
        view.setLineSpacing(Ui.dp(this, monospace ? 5 : 7), 1f);
        view.setTextIsSelectable(true);
        scroll.addView(view);
        column.addView(scroll, new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        addReadingColumn(column);
        if (remote && textAnchor==0 && wantedProgress>0) textAnchor=(int)Math.round(wantedProgress*text.length());
        if (textAnchor > 0) {
            view.addOnLayoutChangeListener(new View.OnLayoutChangeListener() {
                @Override public void onLayoutChange(View v, int l, int t, int r, int b,
                        int oldL, int oldT, int oldR, int oldB) {
                    Layout layout = view.getLayout();
                    if (layout == null) return;
                    view.removeOnLayoutChangeListener(this);
                    int line = layout.getLineForOffset(Math.min(textAnchor, text.length()));
                    scroll.post(new Runnable() {
                        @Override public void run() {
                            scroll.scrollTo(0, layout.getLineTop(line));
                            textAnchor = 0;
                        }
                    });
                }
            });
        }
    }

    private void addReadingColumn(View contents) {
        FrameLayout column = new FrameLayout(this) {
            @Override protected void onMeasure(int width, int height) {
                int available = MeasureSpec.getSize(width);
                int readable = Math.min(available, Ui.dp(getContext(), 736));
                super.onMeasure(MeasureSpec.makeMeasureSpec(readable, MeasureSpec.EXACTLY), height);
            }
        };
        column.setBackgroundColor(Color.WHITE);
        column.addView(contents);
        stage.addView(column, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT, Gravity.CENTER));
    }

    private final class HtmlPage extends WebView {
        HtmlPage() { super(ReaderActivity.this); }

        private int scrollRange() {
            return Math.max(0, computeVerticalScrollRange() - computeVerticalScrollExtent());
        }

        float position() {
            int range = scrollRange();
            return range > 0 ? Math.min(1f, getScrollY() / (float) range) : htmlPosition;
        }

        @Override protected void onDraw(android.graphics.Canvas canvas) {
            super.onDraw(canvas);
            int range = scrollRange();
            if (htmlPosition > 0 && range > 0) {
                scrollTo(0, Math.round(range * htmlPosition));
                htmlPosition = 0;
            }
        }
    }

    private void showHtml() {
        String html = readText();
        if (html == null) {
            notice("这个网页文件无法读取");
            return;
        }
        if(remote && htmlPosition<=0)htmlPosition=(float)wantedProgress;
        HtmlPage view = new HtmlPage();
        htmlPage = view;
        WebSettings settings = view.getSettings();
        // A packed page is untrusted input: no scripts, no network, no file access.
        settings.setJavaScriptEnabled(false);
        settings.setBlockNetworkLoads(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setLoadsImagesAutomatically(false);
        settings.setUseWideViewPort(true);
        settings.setLoadWithOverviewMode(true);
        settings.setDefaultTextEncodingName("UTF-8");
        view.setWebViewClient(new android.webkit.WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView web, android.webkit.WebResourceRequest request) {
                return true;
            }
            @Override public android.webkit.WebResourceResponse shouldInterceptRequest(WebView web,
                    android.webkit.WebResourceRequest request) {
                String scheme = request.getUrl().getScheme();
                if ("data".equals(scheme) || "about".equals(scheme)) return null;
                return new android.webkit.WebResourceResponse("text/plain", "UTF-8",
                        new java.io.ByteArrayInputStream(new byte[0]));
            }
        });
        view.setBackgroundColor(0xFFFFFFFF);
        view.loadDataWithBaseURL(null, Html.fit(html), "text/html", "UTF-8", null);
        addReadingColumn(view);
    }

    /** Nothing in-app renders this format, so offer the two useful exits instead. */
    private void unsupported() {
        stage.removeAllViews();
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setPadding(Ui.dp(this, 34), 0, Ui.dp(this, 34), 0);

        TextView mark = Ui.text(this, "⇱", 30f, 0xFFB9C6C1);
        mark.setGravity(Gravity.CENTER);
        box.addView(mark);

        String extension = record.name.lastIndexOf('.') >= 0
                ? record.name.substring(record.name.lastIndexOf('.')).toLowerCase(Locale.ROOT) : "";
        TextView message = Ui.text(this,
                "应用内没有 " + extension + " 的阅读器\n\n"
                        + "可以交给设备上已安装的应用打开，"
                        + "或保存到「下载」后再用电脑处理。",
                13.5f, Ui.MUTED);
        message.setGravity(Gravity.CENTER);
        message.setLineSpacing(Ui.dp(this, 5), 1f);
        LinearLayout.LayoutParams messageParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        messageParams.topMargin = Ui.dp(this, 12);
        box.addView(message, messageParams);

        TextView open = Ui.text(this, "用其他应用打开", 13.5f, 0xFFFFFFFF);
        open.setGravity(Gravity.CENTER);
        open.setPadding(Ui.dp(this, 22), Ui.dp(this, 11), Ui.dp(this, 22), Ui.dp(this, 11));
        open.setBackground(Ui.round(this, Ui.TEAL, 20));
        open.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { OpenWith.openWith(ReaderActivity.this, record, remote ? file : null); }
        });
        LinearLayout.LayoutParams openParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        openParams.topMargin = Ui.dp(this, 22);
        box.addView(open, openParams);

        TextView save = Ui.text(this, "保存到「下载」", 13.5f, Ui.TEAL);
        save.setGravity(Gravity.CENTER);
        save.setPadding(Ui.dp(this, 22), Ui.dp(this, 10), Ui.dp(this, 22), Ui.dp(this, 10));
        save.setBackground(Ui.round(this, Ui.SOFT, 20));
        save.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { OpenWith.saveToDownloads(ReaderActivity.this, record, remote ? file : null); }
        });
        LinearLayout.LayoutParams saveParams = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        saveParams.topMargin = Ui.dp(this, 10);
        box.addView(save, saveParams);

        stage.addView(box, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    /** Reads the file as text, or null when it is binary or oversized. */
    private String readText() {
        byte[] bytes = Html.read(file, MAX_TEXT);
        return bytes == null ? null : Html.decode(bytes);
    }

    // --------------------------------------------------------------- notice

    private void notice(String message) {
        stage.removeAllViews();
        TextView view = Ui.text(this, message, 14f, Ui.MUTED);
        view.setGravity(Gravity.CENTER);
        view.setLineSpacing(Ui.dp(this, 5), 1f);
        view.setPadding(Ui.dp(this, 36), 0, Ui.dp(this, 36), 0);
        stage.addView(view, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }
}

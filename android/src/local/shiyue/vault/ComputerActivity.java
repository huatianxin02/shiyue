package local.shiyue.vault;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.net.Uri;
import android.widget.Toast;
import java.util.Collections;
import java.util.List;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.Editable;
import android.text.InputFilter;
import android.text.InputType;
import android.text.TextUtils;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.view.WindowInsets;
import android.view.inputmethod.EditorInfo;
import android.widget.ArrayAdapter;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.File;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

/** Browse the selected computer without inserting its metadata into the on-device library. */
public final class ComputerActivity extends Activity implements FileAdapter.Listener {
    private static final String[] KINDS = {"", "document", "image", "video"};
    private static final String[] KIND_NAMES = {"全部类型", "文档", "图片", "视频"};

    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService reads = Executors.newFixedThreadPool(2);
    private final ExecutorService connections = Executors.newSingleThreadExecutor();
    private final LinkedHashMap<String, String> collections = new LinkedHashMap<String, String>();
    private final ArrayList<Integer> previousOffsets = new ArrayList<Integer>();
    private static final int PICK_UPLOAD=220;
    private OfflineStore offline;
    private final ExecutorService syncing=Executors.newSingleThreadExecutor();
    private Future<?> syncTask;
    private volatile int syncGeneration;
    private boolean autoSync, online, canUpload, resumed;
    private TextView offlineButton, uploadButton, syncStatus;
    private MacClient client;
    private boolean paired, ready, wide, loading, listFailed;
    private String host = "", query = "", kind = "", collection = "";
    private int offset, total, visibleCount, listGeneration, restoredPosition;
    private volatile int downloadGeneration;
    private volatile boolean closed;
    private Future<?> listTask, pairTask, downloadTask;
    private int pairGeneration;
    private LinearLayout frame, content, rail, filters, pageBar;
    private EditText search;
    private TextView connection, status, previous, next, range, listAction;
    private ListView list, shelfList;
    private FileAdapter adapter;
    private AlertDialog pairingDialog, downloadDialog;

    private final Runnable refreshQuery = new Runnable() {
        public void run() { loadPage(); }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        client = new MacClient(getApplicationContext());
        if (state != null) {
            query = state.getString("q", "");
            kind = state.getString("kind", "");
            collection = state.getString("collection", "");
            offset = state.getInt("offset");
            restoredPosition = state.getInt("position");
            ArrayList<Integer> saved = state.getIntegerArrayList("history");
            if (saved != null) previousOffsets.addAll(saved);
        }
        wide = getResources().getConfiguration().screenWidthDp >= 740;
        createScreen();
        connections.execute(new Runnable() {
            public void run() {
                final OfflineStore localCopies=OfflineStore.get(getApplicationContext());
                final String savedHost = client.host();
                final boolean savedPair = client.paired();
                main.post(new Runnable() {
                    public void run() {
                        if (closed) return;
                        offline=localCopies; offlineButton.setEnabled(true);
                        ready = true;
                        host = savedHost;
                        paired = savedPair;
                        updateConnection();
                        if (paired) loadPage();
                        else disconnected();
                    }
                });
            }
        });
    }

    @Override protected void onSaveInstanceState(Bundle state) {
        super.onSaveInstanceState(state);
        state.putString("q", query);
        state.putString("kind", kind);
        state.putString("collection", collection);
        state.putInt("offset", offset);
        state.putIntegerArrayList("history", new ArrayList<Integer>(previousOffsets));
        state.putInt("position", Math.max(0, list.getFirstVisiblePosition()));
    }

    @Override protected void onResume() {
        super.onResume();
        autoSync=true;
        if (resumed && paired && ready) loadPage();
        resumed=true;
    }

    @Override protected void onDestroy() {
        closed = true;
        invalidateList();
        cancelDownload();
        if (pairingDialog != null) pairingDialog.dismiss();
        cancelSync();syncing.shutdownNow();
        reads.shutdownNow();
        connections.shutdownNow();
        super.onDestroy();
    }

    private int dp(int value) { return Ui.dp(this, value); }
    private LinearLayout column() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        return layout;
    }

    private TextView button(String label, View.OnClickListener listener) {
        TextView view = Ui.bold(Ui.text(this, label, 14, Ui.TEAL));
        view.setGravity(Gravity.CENTER);
        view.setMinHeight(dp(44));
        view.setPadding(dp(12), 0, dp(12), 0);
        view.setSingleLine(true);
        view.setEllipsize(TextUtils.TruncateAt.END);
        view.setBackground(Ui.round(this, Ui.SOFT, 9));
        view.setOnClickListener(listener);
        return view;
    }

    private void createScreen() {
        frame = column();
        frame.setBackgroundColor(Ui.PAPER);
        frame.setFocusableInTouchMode(true);
        if (Build.VERSION.SDK_INT >= 30) {
            frame.setOnApplyWindowInsetsListener(new View.OnApplyWindowInsetsListener() {
                public WindowInsets onApplyWindowInsets(View v, WindowInsets insets) {
                    android.graphics.Insets pad = insets.getInsets(WindowInsets.Type.systemBars()
                            | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
                    v.setPadding(pad.left, pad.top, pad.right, pad.bottom);
                    return insets;
                }
            });
        } else frame.setFitsSystemWindows(true);
        setContentView(frame);
        LinearLayout header = new LinearLayout(this);
        header.setGravity(Gravity.CENTER_VERTICAL);
        header.setPadding(dp(8), dp(6), dp(14), dp(6));
        frame.addView(header);
        TextView back = Ui.iconButton(this, "back", "返回本机资料");
        back.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) { finish(); }
        });
        header.addView(back, Ui.lp(dp(44), dp(44)));
        header.addView(Ui.bold(Ui.text(this, "电脑资料", wide ? 24 : 21, Ui.INK)), Ui.lp(0, -2, 1));
        connection = button("连接设置", new View.OnClickListener() {
            public void onClick(View v) { showConnection(); }
        });
        connection.setEnabled(false);
        header.addView(connection);
        LinearLayout tools=new LinearLayout(this);
        tools.setPadding(dp(14),0,dp(14),dp(4));
        tools.setGravity(Gravity.CENTER_VERTICAL);
        offlineButton=button("离线资料",new View.OnClickListener(){
            public void onClick(View v){showOffline();}
        });
        offlineButton.setEnabled(false);
        tools.addView(offlineButton);
        uploadButton=button("上传文件",new View.OnClickListener(){
            public void onClick(View v){
                Intent pick=new Intent(Intent.ACTION_OPEN_DOCUMENT);
                pick.addCategory(Intent.CATEGORY_OPENABLE);pick.setType("*/*");
                try {startActivityForResult(pick,PICK_UPLOAD);}
                catch(android.content.ActivityNotFoundException error){say("系统文件选择器不可用。");}
            }
        });
        uploadButton.setVisibility(View.GONE);
        tools.addView(uploadButton,Ui.margins(Ui.lp(-2,-2),this,6,0,0,0));
        syncStatus=Ui.text(this,"",12,Ui.MUTED);
        syncStatus.setMaxLines(2);syncStatus.setEllipsize(TextUtils.TruncateAt.END);
        tools.addView(syncStatus,Ui.margins(Ui.lp(0,-2,1),this,8,0,0,0));
        frame.addView(tools);
        LinearLayout panes = new LinearLayout(this);
        frame.addView(panes, Ui.lp(-1, 0, 1));
        if (wide) {
            rail = column();
            rail.setPadding(dp(12), dp(10), dp(12), dp(8));
            rail.setBackgroundColor(0xFFF0F5F2);
            panes.addView(rail, Ui.lp(dp(220), -1));
        }
        content = column();
        content.setPadding(dp(wide ? 22 : 14), dp(6), dp(wide ? 22 : 14), dp(4));
        panes.addView(content, Ui.lp(0, -1, 1));
        search = new EditText(this);
        search.setTextSize(15);
        search.setSingleLine(true);
        search.setImeOptions(EditorInfo.IME_ACTION_SEARCH);
        search.setText(query);
        search.setSelection(query.length());
        search.setHint("搜索电脑资料");
        search.setContentDescription("搜索电脑资料");
        search.setTextColor(Ui.INK);
        search.setHintTextColor(Ui.MUTED);
        search.setPadding(dp(14), 0, dp(14), 0);
        search.setBackground(Ui.round(this, 0xFFFFFFFF, Ui.LINE, 12));
        content.addView(search, Ui.lp(-1, dp(46)));
        search.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence s,int start,int count,int after) {}
            public void onTextChanged(CharSequence s,int start,int before,int count) {}
            public void afterTextChanged(Editable s) {
                query = s.toString();
                if (!paired) return;
                resetPages();
                invalidateList();
                setLoading();
                main.postDelayed(refreshQuery, 300);
            }
        });
        filters = new LinearLayout(this);
        if (wide) {
            rail.addView(Ui.bold(Ui.text(this, "文件类型", 13, Ui.MUTED)));
            filters.setOrientation(LinearLayout.VERTICAL);
            rail.addView(filters);
            rail.addView(Ui.bold(Ui.text(this, "资料分类", 13, Ui.MUTED)),
                    Ui.margins(Ui.lp(-1,-2), this, 0, 12, 0, 4));
            shelfList = new ListView(this);
            shelfList.setDivider(null);
            shelfList.setChoiceMode(ListView.CHOICE_MODE_SINGLE);
            rail.addView(shelfList, Ui.lp(-1,0,1));
        } else {
            content.addView(filters, Ui.margins(Ui.lp(-1,-2), this, 0, 6, 0, 0));
        }
        LinearLayout stateRow = new LinearLayout(this);
        stateRow.setGravity(Gravity.CENTER_VERTICAL);
        content.addView(stateRow, Ui.lp(-1,-2));
        status = Ui.text(this, "正在读取连接设置…", 13, Ui.MUTED);
        status.setPadding(0,dp(6),dp(8),dp(6));
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        stateRow.addView(status, Ui.lp(0,-2,1));
        listAction = button("刷新", new View.OnClickListener() {
            public void onClick(View v) {
                if (!paired) { showConnection(); return; }
                if (loading) {
                    invalidateList();
                    failList("已取消请求");
                } else loadPage();
            }
        });
        listAction.setVisibility(View.GONE);
        stateRow.addView(listAction);
        list = new ListView(this);
        list.setDivider(null);
        adapter = new FileAdapter(this, this, false);
        list.setAdapter(adapter);
        content.addView(list, Ui.lp(-1,0,1));
        pageBar = new LinearLayout(this);
        pageBar.setGravity(Gravity.CENTER_VERTICAL);
        content.addView(pageBar, Ui.lp(-1,-2));
        previous = button("上一页", new View.OnClickListener(){
            public void onClick(View v) {
                if (previousOffsets.isEmpty() || loading) return;
                offset = previousOffsets.remove(previousOffsets.size()-1);
                loadPage();
            }
        });
        next = button("下一页", new View.OnClickListener(){
            public void onClick(View v) {
                if (loading || visibleCount == 0 || offset + visibleCount >= total) return;
                previousOffsets.add(offset);
                offset += visibleCount;
                loadPage();
            }
        });
        range = Ui.text(this, "", 13, Ui.MUTED);
        range.setGravity(Gravity.CENTER);
        pageBar.addView(previous);
        pageBar.addView(range, Ui.lp(0, -2, 1));
        pageBar.addView(next);
        pageBar.setVisibility(View.GONE);
        renderFilters();
    }

    private void updateConnection() {
        connection.setEnabled(ready);
        connection.setText(paired ? "连接设置" : "配对电脑");
        search.setEnabled(paired);
        renderFilters();
    }

    private void disconnected() {
        adapter.setRows(new ArrayList<Pack.Record>());
        pageBar.setVisibility(View.GONE);
        listAction.setVisibility(View.GONE);
        status.setText("连接同一局域网，在电脑上开启拾页共享后，点「配对电脑」。");
    }

    private String currentCategory() {
        String path = collections.get(collection);
        return collection.isEmpty() ? "全部分类" : path == null ? "已选分类" : path;
    }

    private int kindIndex() {
        for (int i=0; i<KINDS.length; i++) if (KINDS[i].equals(kind)) return i;
        return 0;
    }

    private void renderFilters() {
        filters.removeAllViews();
        if (wide) {
            for (int i=0;i<KINDS.length;i++) {
                final int index=i;
                boolean selected = i == kindIndex();
                TextView chip = Ui.chip(this, KIND_NAMES[i], selected, Ui.TEAL, Ui.PAPER, Ui.INK, Ui.MUTED);
                chip.setGravity(Gravity.START | Gravity.CENTER_VERTICAL);
                chip.setEnabled(paired);
                chip.setOnClickListener(new View.OnClickListener() {
                    public void onClick(View v) { chooseKind(index); }
                });
                filters.addView(chip, Ui.margins(Ui.lp(-1,-2),this,0,2,0,2));
            }
            final ArrayList<String> ids = categoryIds();
            ArrayList<String> paths = new ArrayList<String>();
            for (String id : ids) paths.add(id.isEmpty() ? "全部分类" : collections.get(id));
            int firstShelf = shelfList.getFirstVisiblePosition();
            View topShelf = shelfList.getChildAt(0);
            int shelfOffset = topShelf == null ? 0 : topShelf.getTop() - shelfList.getPaddingTop();
            shelfList.setAdapter(new ArrayAdapter<String>(this, android.R.layout.simple_list_item_activated_1, paths));
            int selectedShelf = ids.indexOf(collection);
            if (selectedShelf >= 0) shelfList.setItemChecked(selectedShelf, true);
            if (firstShelf >= 0 && firstShelf < paths.size()) shelfList.setSelectionFromTop(firstShelf, shelfOffset);
            shelfList.setEnabled(paired);
            shelfList.setOnItemClickListener(new android.widget.AdapterView.OnItemClickListener() {
                public void onItemClick(android.widget.AdapterView<?> p, View v, int position, long id) {
                    chooseCollection(ids.get(position));
                }
            });
        } else {
            TextView kinds = button(KIND_NAMES[kindIndex()] + " ▾", new View.OnClickListener() {
                public void onClick(View v) {
                    new AlertDialog.Builder(ComputerActivity.this).setTitle("文件类型")
                            .setSingleChoiceItems(KIND_NAMES, kindIndex(), new DialogInterface.OnClickListener() {
                                public void onClick(DialogInterface d,int index) { d.dismiss(); chooseKind(index); }
                            }).setNegativeButton("取消",null).show();
                }
            });
            kinds.setEnabled(paired);
            filters.addView(kinds);
            TextView category = button(currentCategory() + " ▾", new View.OnClickListener() {
                public void onClick(View v) {
                    final ArrayList<String> ids=categoryIds();
                    String[] paths=new String[ids.size()];
                    for (int i=0;i<ids.size();i++) paths[i]=i==0 ? "全部分类" : collections.get(ids.get(i));
                    new AlertDialog.Builder(ComputerActivity.this).setTitle("资料分类")
                            .setSingleChoiceItems(paths,ids.indexOf(collection),new DialogInterface.OnClickListener(){
                                public void onClick(DialogInterface d,int index) {d.dismiss();chooseCollection(ids.get(index));}
                            }).setNegativeButton("取消",null).show();
                }
            });
            category.setEnabled(paired);
            filters.addView(category, Ui.margins(Ui.lp(0,-2,1),this,6,0,0,0));
        }
    }

    private ArrayList<String> categoryIds() {
        ArrayList<String> ids = new ArrayList<String>();
        ids.add("");
        ids.addAll(collections.keySet());
        return ids;
    }

    private void chooseKind(int index) {
        kind=KINDS[index]; resetPages(); renderFilters(); loadPage();
    }
    private void chooseCollection(String id) {
        collection=id; resetPages(); renderFilters(); loadPage();
    }
    private void resetPages() { offset=0; restoredPosition=0; previousOffsets.clear(); }

    private void invalidateList() {
        listGeneration++;
        main.removeCallbacks(refreshQuery);
        if (listTask!=null) listTask.cancel(true);
        loading=false;
    }

    private void setLoading() {
        loading=true;
        status.setText("正在从电脑读取资料…");
        listAction.setText("取消");
        listAction.setVisibility(View.VISIBLE);
        list.setVisibility(View.INVISIBLE);
        pageBar.setVisibility(View.GONE);
    }

    private void failList(String message) {
        listFailed=true; online=false;canUpload=false;uploadButton.setVisibility(View.GONE);
        status.setText(message);
        listAction.setText("重试");
        listAction.setVisibility(View.VISIBLE);
        pageBar.setVisibility(View.GONE);
        list.setVisibility(View.INVISIBLE);
    }

    private void loadPage() {
        if (!paired || closed) return;
        invalidateList();
        final int ticket=listGeneration, start=offset;
        final String q=query.trim(), type=kind, category=collection;
        setLoading();
        listTask=reads.submit(new Runnable() {
            public void run() {
                try {
                    final MacClient.Page page=client.list(q,type,category,start);
                    final String connectedHost=client.host();
                    main.post(new Runnable() {
                        public void run() {
                            if (closed || ticket!=listGeneration) return;
                            loading=false;
                            listFailed=false;
                            host=connectedHost;online=true;canUpload=page.canUpload;
                            uploadButton.setVisibility(canUpload ? View.VISIBLE : View.GONE);
                            if(autoSync){
                                autoSync=false;
                                ReadingSync.flushPending(getApplicationContext());
                                startSync(false);
                            }
                            total=page.total;
                            visibleCount=page.files.size();
                            if (visibleCount==0 && start>0) {resetPages();loadPage();return;}
                            collections.clear();
                            collections.putAll(page.collections);
                            renderFilters();
                            adapter.setRows(page.files);
                            list.setVisibility(View.VISIBLE);
                            list.setSelection(restoredPosition);
                            restoredPosition=0;
                            status.setText(visibleCount==0 ? "没有符合条件的电脑资料" : "电脑 " + host + "  ·  " + total + " 份资料");
                            listAction.setText("刷新");
                            listAction.setVisibility(View.VISIBLE);
                            range.setText((offset+1)+"–"+(offset+visibleCount)+" / "+total);
                            boolean hasPrevious=!previousOffsets.isEmpty();
                            boolean hasNext=offset+visibleCount<total && visibleCount>0;
                            previous.setEnabled(hasPrevious); next.setEnabled(hasNext);
                            previous.setAlpha(hasPrevious ? 1f : .45f); next.setAlpha(hasNext ? 1f : .45f);
                            pageBar.setVisibility(hasPrevious || hasNext ? View.VISIBLE : View.GONE);
                        }
                    });
                } catch(final Exception error) {
                    main.post(new Runnable() {
                        public void run() {
                            if (closed || ticket!=listGeneration) return;
                            loading=false; failList(readable(error));
                        }
                    });
                }
            }
        });
    }

    private String readable(Exception error) {
        String message=error.getMessage();
        return message==null || message.isEmpty() ? "连接失败，请检查电脑共享与网络连接" : message;
    }

    private LinearLayout form() {
        LinearLayout result=column();
        result.setPadding(dp(20),dp(10),dp(20),dp(6));
        return result;
    }

    private void showConnection() {
        if (!ready || closed || pairingDialog!=null) return;
        final LinearLayout form=form();
        form.addView(Ui.text(this,"电脑 IPv4 地址",14,Ui.INK));
        final EditText address=new EditText(this);
        address.setSingleLine(true);
        address.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        address.setText(host);
        address.setHint("如 192.168.1.2");
        form.addView(address);
        final TextView discoveryNotice=Ui.text(this,"",13,Ui.MUTED);
        final TextView discover=button("自动查找",new View.OnClickListener(){
            public void onClick(View v){
                final int ticket=++pairGeneration;
                final TextView trigger=(TextView)v;
                trigger.setEnabled(false);trigger.setText("正在查找…");discoveryNotice.setText("");
                connections.execute(new Runnable(){public void run(){
                    String ip=null,reason=null;
                    try{ip=client.discover();}catch(Exception e){reason=readable(e);}
                    final String found=ip,error=reason;
                    main.post(new Runnable(){public void run(){
                        if(closed || ticket!=pairGeneration || pairingDialog==null)return;
                        trigger.setEnabled(true);trigger.setText("自动查找");
                        if(found!=null){address.setText(found);address.setSelection(found.length());address.setError(null);discoveryNotice.setText("已验证这台 Mac，可保存连接。");}
                        else {address.setError(error);discoveryNotice.setText(error);}
                    }});
                }});
            }
        });
        form.addView(discover);
        form.addView(discoveryNotice);
        form.addView(Ui.text(this, paired ? "配对码（同一台电脑更换 IP 时可留空）" : "电脑端显示的六位配对码", 14, Ui.INK));
        final EditText code=new EditText(this);
        code.setSingleLine(true);
        code.setInputType(InputType.TYPE_CLASS_NUMBER);
        code.setFilters(new InputFilter[]{new InputFilter.LengthFilter(6)});
        code.setHint(paired ? "留空沿用当前配对" : "六位数字");
        form.addView(code);
        final TextView message=Ui.text(this,"",13,Ui.MUTED);
        message.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        form.addView(message);
        ScrollView scrolling=new ScrollView(this);scrolling.addView(form);
        AlertDialog.Builder builder=new AlertDialog.Builder(this).setTitle(paired ? "连接设置" : "配对电脑")
                .setView(scrolling).setNegativeButton("取消",null).setPositiveButton(paired ? "保存连接" : "配对",null);
        if (paired) builder.setNeutralButton("断开配对",null);
        final AlertDialog dialog=builder.create();
        pairingDialog=dialog;
        dialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
            public void onDismiss(DialogInterface d) {
                pairGeneration++;
                if (pairTask!=null) pairTask.cancel(true);
                pairingDialog=null;
            }
        });
        dialog.show();
        if (paired) dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                dialog.dismiss();
                forgetComputer();
            }
        });
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                final String ip=address.getText().toString().trim();
                final String digits=code.getText().toString();
                if (ip.isEmpty()) {address.setError("请填写电脑的 IPv4 地址");return;}
                if (!(paired && digits.isEmpty()) && !digits.matches("[0-9]{6}")) {
                    code.setError("请输入六位数字");
                    return;
                }
                final int ticket=++pairGeneration;
                discover.setEnabled(false);
                dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(false);
                if (paired) dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setEnabled(false);
                message.setText(digits.isEmpty() ? "正在验证电脑地址…" : "正在与电脑配对…");
                pairTask=connections.submit(new Runnable() {
                    public void run() {
                        try {
                            client.pair(ip,digits);
                            final String saved=client.host();
                            main.post(new Runnable() {
                                public void run() {
                                    if (closed || ticket!=pairGeneration) return;
                                    paired=true;host=saved;resetPages();collection="";kind="";query="";
                                    search.setText("");
                                    dialog.dismiss();updateConnection();loadPage();
                                }
                            });
                        } catch(final Exception error) {
                            main.post(new Runnable() {
                                public void run() {
                                    if (closed || ticket!=pairGeneration) return;
                                    discover.setEnabled(true);discover.setText("自动查找");
                                    dialog.getButton(AlertDialog.BUTTON_POSITIVE).setEnabled(true);
                                    if (paired) dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setEnabled(true);
                                    message.setText(readable(error));
                                }
                            });
                        }
                    }
                });
            }
        });
    }

    private void forgetComputer() {
        invalidateList();cancelDownload();cancelSync();ready=false;paired=false;online=false;canUpload=false;
        uploadButton.setVisibility(View.GONE);updateConnection();disconnected();
        connections.execute(new Runnable() {
            public void run() {
                client.forget();
                OfflineStore.clear(getApplicationContext());
                final String suggested=client.host();
                main.post(new Runnable() {
                    public void run() {
                        if (closed) return;
                        host=suggested;resetPages();kind="";collection="";collections.clear();
                        search.setText("");ready=true;updateConnection();disconnected();
                    }
                });
            }
        });
    }

    @Override public void onOpen(final Pack.Record record) {
        if (!paired || loading || listFailed || downloadDialog!=null) return;
        if(ReaderActivity.streamable(record)) {ReaderActivity.openStream(this,record);return;}
        final int ticket=++downloadGeneration;
        LinearLayout panel=form();
        final ProgressBar progress=new ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal);
        progress.setIndeterminate(true); panel.addView(progress);
        final TextView caption=Ui.text(this,"正在下载临时副本…",14,Ui.MUTED);
        panel.addView(caption);
        downloadDialog=new AlertDialog.Builder(this).setTitle(record.name).setView(panel)
                .setNegativeButton("取消",null).create();
        downloadDialog.setOnDismissListener(new DialogInterface.OnDismissListener() {
            public void onDismiss(DialogInterface d) { if (ticket==downloadGeneration) cancelDownload(); }
        });
        downloadDialog.show();
        downloadTask=reads.submit(new Runnable() {
            public void run() {
                try {
                    final File file=client.fetch(record,new Pack.Progress() {
                        int lastPercent=-1;
                        public boolean cancelled() {return closed || ticket!=downloadGeneration || Thread.currentThread().isInterrupted();}
                        public void step(int done,int maximum,final String label) {
                            final int percent=maximum>0 ? (int)Math.max(0,Math.min(100,(100L*done)/maximum)) : -1;
                            if (cancelled() || percent==lastPercent) return;
                            lastPercent=percent;
                            main.post(new Runnable() {
                                public void run() {
                                    if (closed || ticket!=downloadGeneration) return;
                                    progress.setIndeterminate(percent<0);progress.setProgress(percent);
                                    caption.setText(percent<0 ? label : label+"  "+percent+"%");
                                }
                            });
                        }
                    });
                    main.post(new Runnable() {
                        public void run() {
                            if (closed || ticket != downloadGeneration || !downloadDialog.isShowing()) {
                                File cached = RemoteFiles.resolve(getApplicationContext(), file.getName());
                                if (file.equals(cached)) cached.delete();
                                return;
                            }
                            cancelDownload();
                            ReaderActivity.openRemote(ComputerActivity.this,record,file);
                        }
                    });
                } catch(final Exception error) {
                    main.post(new Runnable() {
                        public void run() {
                            if (closed || ticket!=downloadGeneration || !downloadDialog.isShowing()) return;
                            cancelDownload();
                            new AlertDialog.Builder(ComputerActivity.this).setTitle("无法打开电脑资料")
                                    .setMessage(readable(error)).setPositiveButton("知道了",null).show();
                        }
                    });
                }
            }
        });
    }

    @Override protected void onActivityResult(int request,int result,Intent data) {
        super.onActivityResult(request,result,data);
        if (request==PICK_UPLOAD && result==RESULT_OK && data!=null && data.getData()!=null) {
            ComputerUpload.start(this,Collections.singletonList(data.getData()),new Runnable(){
                public void run(){if(paired && !closed)loadPage();}
            });
        }
    }

    private void say(String message) {Toast.makeText(this,message,Toast.LENGTH_LONG).show();}

    private void showOffline() {
        offlineButton.setEnabled(false);
        reads.execute(new Runnable(){public void run(){
            final List<Pack.Record> records=offline.available();
            main.post(new Runnable(){public void run(){
                if(closed || isFinishing())return;
                offlineButton.setEnabled(true);
                offlineMenu(records);
            }});
        }});
    }

    private void offlineMenu(final List<Pack.Record> records) {
        String[] actions={"阅读已下载资料（"+records.size()+"）","选择自动缓存的分类",
            syncTask==null?"立即同步":"取消当前同步","清除离线资料"};
        new AlertDialog.Builder(this).setTitle("离线资料").setItems(actions,new DialogInterface.OnClickListener(){
            public void onClick(DialogInterface d,int index) {
                if(index==0) openOfflineList(records);
                else if(index==1) chooseFolders();
                else if(index==2) {
                    if(syncTask==null) startSync(true);
                    else {cancelSync();syncStatus.setText("同步已取消");}
                } else confirmClearOffline();
            }
        }).setNegativeButton("关闭",null).show();
    }

    private void openOfflineList(final List<Pack.Record> records) {
        if(records.isEmpty()) {say("尚无离线资料。连接电脑后可选择自动缓存的分类。");return;}
        String[] labels=new String[records.size()];
        for(int i=0;i<labels.length;i++) {
            Pack.Record f=records.get(i);
            labels[i]=f.name+"  ·  "+FileAdapter.readableSize(f.size);
        }
        new AlertDialog.Builder(this).setTitle("已下载的电脑资料").setItems(labels,new DialogInterface.OnClickListener(){
            public void onClick(DialogInterface d,int i){
                Pack.Record record=records.get(i);
                File object=OfflineStore.resolve(ComputerActivity.this,record);
                if(object==null){say("此资料已移出离线范围。");return;}
                ReaderActivity.openOffline(ComputerActivity.this,record,object);
            }
        }).setNegativeButton("关闭",null).show();
    }

    private void chooseFolders() {
        final LinkedHashMap<String,String> selected=offline.selected();
        final LinkedHashMap<String,String> choices=new LinkedHashMap<>(collections);
        if (!online) choices.putAll(selected);
        if(choices.isEmpty()){say("请先连接有可共享分类的电脑。");return;}
        final List<String> ids=new ArrayList<>(choices.keySet());
        final String[] labels=choices.values().toArray(new String[0]);
        final boolean[] enabled=new boolean[ids.size()];
        for(int i=0;i<enabled.length;i++) enabled[i]=selected.containsKey(ids.get(i));
        LinearLayout intro=form();
        intro.addView(Ui.bold(Ui.text(this,"自动离线的分类",19,Ui.INK)));
        intro.addView(Ui.text(this,"选中分类及其子分类会保存到本机。离线时可读，重新连接后会移除失去读取权限的副本。",13,Ui.MUTED));
        new AlertDialog.Builder(this).setCustomTitle(intro)
            .setMultiChoiceItems(labels,enabled,new DialogInterface.OnMultiChoiceClickListener(){
                public void onClick(DialogInterface d,int i,boolean checked){enabled[i]=checked;}
            }).setNegativeButton("取消",null).setPositiveButton("保存",new DialogInterface.OnClickListener(){
                public void onClick(DialogInterface d,int which){
                    final LinkedHashMap<String,String> chosen=new LinkedHashMap<>();
                    for(int i=0;i<ids.size();i++)if(enabled[i])chosen.put(ids.get(i),labels[i]);
                    cancelSync();
                    try {offline.configure(chosen);}
                    catch(Exception e){say(readable(e));return;}
                    syncStatus.setText("已选择 "+chosen.size()+" 个离线分类");
                    if (paired && online && !chosen.isEmpty()) startSync(true);
                }
            }).show();
    }

    private void confirmClearOffline(){
        new AlertDialog.Builder(this).setTitle("清除离线资料？")
            .setMessage("将移除这台设备的电脑分类订阅和离线副本。")
            .setNegativeButton("取消",null).setPositiveButton("清除",new DialogInterface.OnClickListener(){
                public void onClick(DialogInterface d,int which){
                    cancelSync();OfflineStore.clear(getApplicationContext());syncStatus.setText("离线副本已清除");
                }
            }).show();
    }

    private void cancelSync(){
        syncGeneration++;
        if(syncTask!=null)syncTask.cancel(true);
        syncTask=null;
    }

    private void startSync(final boolean explicit){
        if(syncTask!=null) return;
        if (!paired || offline.selected().isEmpty()) {
            if(explicit) say(paired ? "请先选择需要离线缓存的分类。" : "请先配对电脑。");
            return;
        }
        final int job=++syncGeneration;
        syncStatus.setText("正在更新离线资料…");
        syncTask=syncing.submit(new Runnable(){public void run(){
            String error=null;
            try{
                offline.sync(new MacClient(getApplicationContext()),new Pack.Progress(){
                    long last;
                    public boolean cancelled(){return closed || job!=syncGeneration || Thread.currentThread().isInterrupted();}
                    public void step(final int done,final int total,final String name){
                        long now=android.os.SystemClock.uptimeMillis();
                        if(cancelled() || now-last<350)return;last=now;
                        main.post(new Runnable(){public void run(){
                            if (!closed && job==syncGeneration)syncStatus.setText("同步中 · "+name);
                        }});
                    }
                });
            }catch(Exception e){if(MacClient.revoked(e))OfflineStore.clear(getApplicationContext());error=readable(e);}
            final String failure=error;
            final int cached=failure==null ? offline.available().size() : 0;
            main.post(new Runnable(){public void run(){
                if(closed || job!=syncGeneration)return;
                syncTask=null;
                syncStatus.setText(failure==null ? "已缓存 "+cached+" 份" : "同步未完成");
                if(explicit && failure!=null)say(failure);
            }});
        }});
    }

    @Override public void onActions(Pack.Record record) { onOpen(record); }

    private void cancelDownload() {
        downloadGeneration++;
        if (downloadTask!=null) downloadTask.cancel(true);
        AlertDialog dialog=downloadDialog; downloadDialog=null;
        if (dialog!=null && dialog.isShowing()) dialog.dismiss();
    }
}

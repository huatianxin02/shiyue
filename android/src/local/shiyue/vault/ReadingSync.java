package local.shiyue.vault;

import android.content.Context;
import android.content.SharedPreferences;
import android.os.Handler;
import android.os.Looper;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.io.IOException;
import java.util.Iterator;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Per-version reading state. Remember the last confirmed value of each locally edited field. */
final class ReadingSync {
    interface Observer { void update(JSONObject snapshot, String status); }
    private static final Object LOCK = new Object();
    private static final ExecutorService NETWORK = Executors.newSingleThreadExecutor();
    private static final java.util.Set<String> BACKGROUND = new java.util.HashSet<>();
    static void flushPending(Context context) {
        Context app=context.getApplicationContext();
        if(!new MacClient(app).paired()) return;
        SharedPreferences records=app.getSharedPreferences("cross_reading_v1",Context.MODE_PRIVATE);
        for(String key:records.getAll().keySet()){
            if(!key.matches("[a-f0-9]{32}\\.[a-f0-9]{64}"))continue;
            Pack.Record r=new Pack.Record();r.id=key.substring(0,32);r.sha=key.substring(33);
            final ReadingSync sync=new ReadingSync(app,r,null);
            synchronized(LOCK){
                if(sync.data().optJSONObject("edits").length()==0 || !BACKGROUND.add(key))continue;
            }
            sync.sync();
        }
    }
    private final Handler main = new Handler(Looper.getMainLooper());
    private final SharedPreferences prefs;
    private final String key;
    private final MacClient client;
    private final Pack.Record record;
    private Observer observer;
    private boolean queued;
    volatile boolean conflict;
    private volatile String status = "平板记录";
    private final boolean background;

    ReadingSync(Context context, Pack.Record record, Observer observer) {
        this.record=record; this.observer=observer;this.background=observer==null;
        client=new MacClient(context); prefs=context.getSharedPreferences("cross_reading_v1",Context.MODE_PRIVATE);
        key=record.id+"."+record.sha;
    }

    static JSONObject obj(Object... pairs) {
        JSONObject o=new JSONObject();
        for(int i=0;i<pairs.length;i+=2) put(o,(String)pairs[i],pairs[i+1]);
        return o;
    }
    private static void put(JSONObject o,String k,Object v) {
        try { o.put(k,v); } catch(JSONException e){throw new IllegalArgumentException(e);}
    }
    private static JSONObject parse(String s) {
        try{return new JSONObject(s);}catch(JSONException e){throw new IllegalStateException("阅读记录格式有误",e);}
    }
    private JSONObject data() {
        String raw=prefs.getString(key,null);
        if(raw!=null) return parse(raw);
        return obj("base",obj("progress",0d,"starred",record.starred!=0,"bookmarks",new JSONArray(),
                "annotations",new JSONArray(),"revision",0),"edits",new JSONObject());
    }
    private void persist(JSONObject data) { prefs.edit().putString(key,data.toString()).apply(); }
    private static String collection(String op) {return op.endsWith("Bookmark")?"bookmarks":"annotations";}
    private static String itemId(String op,Object value) {
        return op.startsWith("put")?((JSONObject)value).optString("id"):(String)value;
    }
    private static Object currentValue(JSONObject base,String op,Object value) {
        if(op.equals("progress"))return base.optDouble(op,0);
        if(op.equals("starred"))return base.optBoolean(op,false);
        String id=itemId(op,value); JSONArray entries=base.optJSONArray(collection(op));
        if(entries!=null)for(int i=0;i<entries.length();i++){
            JSONObject item=entries.optJSONObject(i);
            if(item!=null && id.equals(item.optString("id")))return item;
        }
        return JSONObject.NULL;
    }
    private static boolean equalValue(Object a,Object b) {
        if(a instanceof Number && b instanceof Number)
            return Math.abs(((Number)a).doubleValue()-((Number)b).doubleValue())<0.0000001;
        if(a instanceof JSONObject && b instanceof JSONObject){
            JSONObject x=(JSONObject)a,y=(JSONObject)b;
            return x.optString("id").equals(y.optString("id")) && x.optString("text").equals(y.optString("text"))
                    && equalValue(x.optDouble("progress"),y.optDouble("progress"));
        }
        return a.equals(b);
    }
    private static void apply(JSONObject state,String op,Object value) {
        if(op.equals("progress")||op.equals("starred")){
            put(state,op,value);if(op.equals("progress"))put(state,"hasProgress",true);return;
        }
        String name=collection(op),id=itemId(op,value);
        JSONArray old=state.optJSONArray(name),updated=new JSONArray();
        if(old!=null)for(int i=0;i<old.length();i++){
            JSONObject entry=old.optJSONObject(i);
            if(entry!=null&&!id.equals(entry.optString("id")))updated.put(entry);
        }
        if(op.startsWith("put"))updated.put(value);
        put(state,name,updated);
    }
    private static JSONObject overlay(JSONObject data) {
        JSONObject view=parse(data.optJSONObject("base").toString()), edits=data.optJSONObject("edits");
        for(Iterator<String> it=edits.keys();it.hasNext();){
            JSONObject e=edits.optJSONObject(it.next());
            apply(view,e.optString("op"),e.opt("value"));
        }
        return view;
    }
    JSONObject current() { synchronized(LOCK){return overlay(data());} }
    String status() {return status;}
    void detach(){observer=null;}
    void edit(String op,Object value) {
        String field=op.equals("progress")||op.equals("starred")?op:collection(op)+"/"+itemId(op,value);
        synchronized(LOCK){
            JSONObject data=data(), edits=data.optJSONObject("edits"),old=edits.optJSONObject(field);
            Object before=old!=null?old.opt("before"):currentValue(data.optJSONObject("base"),op,value);
            put(edits,field,obj("op",op,"value",value,"before",before,"tag",UUID.randomUUID().toString()));
            persist(data);
        }
        status="已存平板，待同步";
        sync();
    }
    void resolve(boolean keepLocal){
        synchronized(LOCK){
            JSONObject d=data(), edits=d.optJSONObject("edits"),base=d.optJSONObject("base");
            java.util.List<String> discard=new java.util.ArrayList<>();
            for(Iterator<String> it=edits.keys();it.hasNext();){
                String field=it.next();
                JSONObject e=edits.optJSONObject(field);
                Object now=currentValue(base,e.optString("op"),e.opt("value"));
                if(equalValue(now,e.opt("before")))continue;
                if(keepLocal)put(e,"before",now);else discard.add(field);
            }
            for(String field:discard)edits.remove(field);
            persist(d);
        }
        conflict=false;notifyUi();sync();
    }
    private void notifyUi(){
        main.post(new Runnable(){public void run(){if(observer!=null)observer.update(current(),status);}});
    }
    void sync(){
        synchronized(this){if(queued)return;queued=true;}
        NETWORK.execute(new Runnable(){public void run(){
            boolean success=false;
            try { if(!client.paired())throw new IOException("未连接电脑"); flush();success=true; }
            catch(Exception e){status="保存在平板 · 暂未同步";}
            finally{
                synchronized(ReadingSync.this){queued=false;}
                if(background)synchronized(LOCK){BACKGROUND.remove(key);}
                notifyUi();
                // A final UI edit can arrive after flush observed an empty queue.
                if(success && !conflict){
                    synchronized(LOCK){if(data().optJSONObject("edits").length()>0)sync();}
                }
            }
        }});
    }
    private void flush() throws IOException {
        JSONObject server=client.readState(record);
        if(!server.has("revision"))throw new IOException("电脑尚未支持阅读同步");
        conflict=false;
        while(true){
            String field; JSONObject e;
            synchronized(LOCK){
                JSONObject d=data();put(d,"base",server);persist(d);
                JSONObject edits=d.optJSONObject("edits");
                if(edits.length()==0){status="已与电脑同步";return;}
                field=edits.keys().next();e=edits.optJSONObject(field);
            }
            String op=e.optString("op");Object value=e.opt("value"),now=currentValue(server,op,value);
            Object desired=op.startsWith("delete")?JSONObject.NULL:value;
            if(!equalValue(now,desired)){
                if(!equalValue(now,e.opt("before"))){conflict=true;status="两端都有修改 · 需要核对";return;}
                int revision=server.optInt("revision");
                try{ server=client.updateState(record,obj("revision",revision,op,value)); }
                catch(IOException error){
                    // A lost reply or simultaneous edit can advance the server after our GET.
                    JSONObject observed=client.readState(record);
                    if(observed.optInt("revision",-1)==revision)throw error;
                    server=observed;continue;
                }
                if(!server.has("revision"))throw new IOException("电脑未返回阅读状态");
            }
            synchronized(LOCK){
                JSONObject d=data(),edits=d.optJSONObject("edits"),latest=edits.optJSONObject(field);
                put(d,"base",server);
                if(latest!=null){
                    if(e.optString("tag").equals(latest.optString("tag")))edits.remove(field);
                    else put(latest,"before",currentValue(server,op,value));
                }
                persist(d);
            }
        }
    }
}

package local.shiyue.vault;

import android.content.Context;
import android.util.AtomicFile;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.*;

/** App-private, opt-in copies. A completed catalog is committed before new bytes become readable. */
final class OfflineStore {
    private static OfflineStore instance;
    private final File root, objects;
    private final AtomicFile index;
    private LinkedHashMap<String,String> folders = new LinkedHashMap<>();
    private LinkedHashMap<String,Entry> entries = new LinkedHashMap<>();
    private long generation;
    private final Object syncLock = new Object();

    private static final class Entry {
        final Pack.Record file;
        final Set<String> folders = new LinkedHashSet<>();
        Entry(Pack.Record file) { this.file=file; }
    }

    static synchronized OfflineStore get(Context context) {
        if (instance == null) instance = new OfflineStore(context.getApplicationContext());
        return instance;
    }

    static File resolve(Context context, Pack.Record file) { return get(context).resolve(file); }
    static void clear(Context context) { get(context).clearAll(); }

    private OfflineStore(Context context) {
        root = new File(context.getFilesDir(),"computer-offline");
        objects = new File(root,"objects");
        index = new AtomicFile(new File(root,"index.json"));
        try {
            JSONObject data = new JSONObject(new String(index.readFully(),StandardCharsets.UTF_8));
            JSONObject selected = data.getJSONObject("folders");
            Iterator<String> keys = selected.keys();
            while (keys.hasNext()) {
                String key=keys.next(); folders.put(key, selected.getString(key));
            }
            JSONArray files=data.getJSONArray("entries");
            for (int i=0;i<files.length();i++) {
                JSONObject row=files.getJSONObject(i);
                Pack.Record f=new Pack.Record();
                f.id=row.getString("id"); f.sha=row.getString("sha");f.name=row.getString("name");
                f.kind=row.getString("kind");f.size=row.getLong("size");f.addedAt=row.optString("added");
                f.starred=row.optInt("starred");f.tags=row.optString("tags");
                if (!valid(f)) continue;
                Entry e=new Entry(f);
                readStrings(row.optJSONArray("labels"),f.shelves);
                readStrings(row.getJSONArray("folders"),e.folders);
                e.folders.retainAll(folders.keySet());
                if (!e.folders.isEmpty()) entries.put(f.id,e);
            }
        } catch (FileNotFoundException ignored) {
            // First launch.
        } catch (Exception invalid) {
            folders.clear();entries.clear();index.delete();
        }
        prune();
    }

    private static void readStrings(JSONArray a,Collection<String> out) throws JSONException {
        if (a!=null) for (int i=0;i<a.length();i++) out.add(a.getString(i));
    }

    private static boolean valid(Pack.Record f) {
        return f!=null && f.id!=null && f.id.matches("[0-9a-f]{32}") && f.sha!=null
                && f.sha.matches("[0-9a-f]{64}") && f.size>=0 && RemoteFiles.validName(f.name);
    }
    synchronized LinkedHashMap<String,String> selected() {return new LinkedHashMap<>(folders);}

    private synchronized File resolve(Pack.Record f) {
        if (!valid(f)) return null;
        Entry entry=entries.get(f.id);
        if (entry==null || !entry.file.sha.equals(f.sha) || entry.file.size!=f.size) return null;
        File file=new File(objects,f.sha);
        return file.isFile() && file.length()==f.size ? file : null;
    }

    synchronized List<Pack.Record> available() {
        List<Pack.Record> records=new ArrayList<>();
        for (Entry e:entries.values()) if (resolve(e.file)!=null) records.add(e.file);
        return records;
    }

    private synchronized void clearAll() {
        generation++;
        folders=new LinkedHashMap<>();entries=new LinkedHashMap<>();index.delete();prune();
    }

    synchronized void configure(LinkedHashMap<String,String> desired) throws IOException {
        if (folders.equals(desired)) return;
        LinkedHashMap<String,Entry> kept=new LinkedHashMap<>();
        for (Entry old:entries.values()) {
            Entry next=new Entry(old.file);next.folders.addAll(old.folders);next.folders.retainAll(desired.keySet());
            if (!next.folders.isEmpty()) kept.put(old.file.id,next);
        }
        write(desired,kept);
        generation++;
    }

    private void prune() {
        Set<String> keep=new HashSet<>();
        for (Entry e:entries.values()) keep.add(e.file.sha);
        File[] local=objects.listFiles();
        if (local!=null) for (File f:local) if (f.isFile() && !keep.contains(f.getName())) f.delete();
    }

    private void write(LinkedHashMap<String,String> selected, LinkedHashMap<String,Entry> listed) throws IOException {
        if (!objects.isDirectory() && !objects.mkdirs() && !objects.isDirectory()) throw new IOException("无法创建离线目录。");
        FileOutputStream stream=null;
        try {
            JSONArray files=new JSONArray();
            for (Entry e:listed.values()) {
                Pack.Record f=e.file;
                files.put(new JSONObject().put("id",f.id).put("sha",f.sha).put("name",f.name).put("kind",f.kind)
                        .put("size",f.size).put("added",f.addedAt).put("tags",f.tags).put("starred",f.starred)
                        .put("labels",new JSONArray(f.shelves)).put("folders",new JSONArray(e.folders)));
            }
            JSONObject data=new JSONObject().put("folders",new JSONObject(selected)).put("entries",files);
            stream=index.startWrite();
            stream.write(data.toString().getBytes(StandardCharsets.UTF_8));index.finishWrite(stream);
        } catch (Exception e) {
            if (stream!=null) index.failWrite(stream);
            throw new IOException("离线目录保存失败。",e);
        }
        folders=new LinkedHashMap<>(selected);entries=listed;prune();
    }

    private synchronized void check(long ticket,Pack.Progress progress) throws InterruptedIOException {
        if (ticket!=generation || Thread.currentThread().isInterrupted() || progress.cancelled())
            throw new InterruptedIOException("同步已取消。");
    }

    void sync(MacClient client, Pack.Progress progress) throws IOException {
        synchronized(syncLock) {
            long ticket;
            synchronized(this) { ticket=generation; if (folders.isEmpty()) return; }
            MacClient.Page catalog=client.list("","","",0);
            LinkedHashMap<String,String> wanted;
            synchronized(this) {
                check(ticket,progress);wanted=selected();
                wanted.keySet().retainAll(catalog.collections.keySet());
                for (String id:wanted.keySet()) wanted.put(id,catalog.collections.get(id));
                configure(wanted);
                ticket=generation;
            }
            LinkedHashMap<String,Entry> collected=new LinkedHashMap<>();
            for (String folder:wanted.keySet()) {
                int at=0;String firstRevision=null;
                do {
                    check(ticket,progress);
                    MacClient.Page page=client.list("","",folder,at);
                    if (firstRevision==null) firstRevision=page.revision;
                    else if (page.files.isEmpty() || !Objects.equals(firstRevision,page.revision))
                        throw new IOException("电脑资料在同步中有变动，请重新同步。");
                    for (Pack.Record f:page.files) {
                        if (!valid(f)) throw new IOException("电脑返回的文件信息无效。");
                        Entry entry=collected.get(f.id);
                        if (entry==null) {entry=new Entry(f);collected.put(f.id,entry);}
                        if (!entry.file.sha.equals(f.sha)) throw new IOException("电脑资料已更新，请重新同步。");
                        entry.folders.add(folder);
                    }
                    at+=page.files.size();
                    if (at>=page.total) break;
                    if (page.files.isEmpty()) throw new IOException("电脑分页结果不完整。");
                } while(true);
            }
            synchronized(this) {
                check(ticket,progress);
                write(wanted,collected);
            }
            int done=0, skipped=0;
            for (Entry entry:collected.values()) {
                check(ticket,progress);
                Pack.Record f=entry.file;
                progress.step(done,collected.size(),f.name);
                if (resolve(f)==null) {
                    File downloaded;
                    try {
                        downloaded=client.fetch(f,progress);
                    } catch (IOException error) {
                        if (!MacClient.unavailable(error)) throw error;
                        skipped++;
                        continue;
                    }
                    try {
                        synchronized(this) {
                            check(ticket,progress);
                            Files.move(downloaded.toPath(),new File(objects,f.sha).toPath(),StandardCopyOption.REPLACE_EXISTING);
                        }
                    } finally { downloaded.delete(); }
                }
                done++;
            }
            if (skipped>0) throw new IOException("已缓存 "+done+" 份，另有 "+skipped+" 份原件离线或已变更。");
            progress.step(done,done,"离线资料已更新");
        }
    }
}

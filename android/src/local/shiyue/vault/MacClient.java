package local.shiyue.vault;

import android.content.Context;
import android.os.Build;
import android.database.Cursor;
import android.provider.OpenableColumns;
import java.io.FileInputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import android.content.SharedPreferences;
import android.net.Uri;
import local.shiyue.vault.tablet.R;
import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InterruptedIOException;
import java.net.Proxy;
import java.net.URL;
import java.net.ConnectException;
import java.net.NoRouteToHostException;
import java.net.SocketTimeoutException;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.GeneralSecurityException;
import java.security.MessageDigest;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.UUID;
import javax.net.ssl.HostnameVerifier;
import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLContext;
import javax.net.ssl.SSLException;
import javax.net.ssl.SSLSession;
import javax.net.ssl.SSLSocketFactory;
import javax.net.ssl.TrustManager;
import javax.net.ssl.X509TrustManager;

/** Paired HTTPS client. Only the certificate of the user's Mac is accepted. */
final class MacClient {
    private final Context context;
    private final SharedPreferences prefs;
    private volatile SSLSocketFactory sockets;
    private final String defaultHost;
    private String lastFilter = "";
    private String revision = "";

    static final class Page {
        final List<Pack.Record> files = new ArrayList<>();
        final LinkedHashMap<String,String> collections = new LinkedHashMap<>();
        int total;
        boolean canUpload;
        String revision;
    }

    MacClient(Context context) {
        this.context = context.getApplicationContext();
        prefs = context.getSharedPreferences("computer",Context.MODE_PRIVATE);
        defaultHost = context.getString(R.string.mac_address);
    }

    String host() { return prefs.getString("host",defaultHost); }
    private String token() { return prefs.getString("token",""); }
    boolean paired() { return !token().isEmpty(); }
    void forget() {
        prefs.edit().clear().commit();
        OfflineStore.clear(context);
    }
    String discover() throws IOException { return new LanDiscovery(context).find(this); }

    boolean isMac(String ip) {
        try {
            HttpsURLConnection c=connection(ip,"/v1/identity","",null);
            try {
                c.setConnectTimeout(1400);
                c.setReadTimeout(1800);
                return "shiyue".equals(json(body(c)).optString("service"));
            } finally { c.disconnect(); }
        } catch (IOException | RuntimeException e) {
            return false;
        }
    }

    private static final class ResponseError extends IOException {
        final int status;
        ResponseError(int status,String message) {super(message);this.status=status;}
    }
    static boolean revoked(Throwable e) {return e instanceof ResponseError && ((ResponseError)e).status==401;}

    static boolean unavailable(Throwable e) {
        if (!(e instanceof ResponseError)) return false;
        int code=((ResponseError)e).status;
        return code==404 || code==409;
    }

    private JSONObject autoGet(String path) throws IOException {
        String key=token(),address=host();
        if (key.isEmpty()) throw new IOException("请先配对电脑。");
        try {
            return request(address,path,key,null);
        } catch (IOException e) {
            if (e instanceof ResponseError || e instanceof InterruptedIOException || Thread.currentThread().isInterrupted()) throw e;
            String found=discover();
            if (!key.equals(token())) throw new IOException("配对已改变。");
            JSONObject response=request(found,path,key,null);
            if (key.equals(token())) prefs.edit().putString("host",found).apply();
            return response;
        }
    }

    private static String checkedHost(String host) throws IOException {
        String[] parts = host.split("\\.",-1);
        if (parts.length==4) {
            for (String part : parts) {
                if (!part.matches("0|[1-9][0-9]{0,2}") || Integer.parseInt(part)>255)
                    throw new IOException("请输入有效的局域网 IPv4 地址。");
            }
            int a=Integer.parseInt(parts[0]), b=Integer.parseInt(parts[1]);
            if (a==10 || a==192 && b==168 || a==172 && b>=16 && b<=31) return host;
        }
        throw new IOException("请填写 Mac 共享窗口中的局域网地址。");
    }

    private synchronized SSLSocketFactory sockets() throws IOException {
        if (sockets != null) return sockets;
        try (InputStream pem=context.getResources().openRawResource(R.raw.shiyue_mac)) {
            X509Certificate cert=(X509Certificate) CertificateFactory.getInstance("X.509").generateCertificate(pem);
            SSLContext tls=SSLContext.getInstance("TLS");
            tls.init(null,new TrustManager[]{new PinnedTrust(cert)},null);
            sockets=tls.getSocketFactory();
            return sockets;
        } catch (GeneralSecurityException e) {
            throw new IOException("无法加载 Mac 身份证书。",e);
        }
    }

    private static final class PinnedTrust implements X509TrustManager {
        private final X509Certificate expected;
        PinnedTrust(X509Certificate expected) { this.expected=expected; }
        @Override public X509Certificate[] getAcceptedIssuers() {return new X509Certificate[]{expected};}
        @Override public void checkClientTrusted(X509Certificate[] chain,String type) throws CertificateException {
            throw new CertificateException("Client certificates unsupported");
        }
        @Override public void checkServerTrusted(X509Certificate[] chain,String type) throws CertificateException {
            if (chain==null || chain.length==0 || !expected.equals(chain[0])) throw new CertificateException("Mac identity mismatch");
            expected.checkValidity();
        }
    }

    private HttpsURLConnection connection(final String host,String path,String token,String code) throws IOException {
        URL url=new URL("https",checkedHost(host),39280,path);
        HttpsURLConnection c=(HttpsURLConnection)url.openConnection(Proxy.NO_PROXY);
        c.setSSLSocketFactory(sockets());
        // The paired identity is the exact pinned leaf, independent of the Mac's DHCP address.
        c.setHostnameVerifier(new HostnameVerifier(){
            @Override public boolean verify(String hostname,SSLSession session) {
                return host.equals(hostname) && session.isValid();
            }
        });
        c.setConnectTimeout(3400);
        c.setRequestProperty("X-Shiyue-Model",Uri.encode(Build.MODEL));
        c.setReadTimeout(path.startsWith("/v1/files/") ? 120000 : 16000);
        c.setInstanceFollowRedirects(false);
        c.setUseCaches(false);
        c.setRequestProperty("Accept-Encoding","identity");
        if (code!=null) {
            c.setRequestMethod("POST");
            c.setRequestProperty("X-Pair-Code",code);
        } else {
            c.setRequestProperty("Authorization","Bearer "+token);
        }
        return c;
    }

    private static JSONObject json(InputStream stream) throws IOException {
        if (stream==null) throw new IOException("电脑未返回有效数据。");
        try (InputStream in=stream; ByteArrayOutputStream buf=new ByteArrayOutputStream()) {
            byte[] chunk=new byte[8192];
            int count;
            while ((count=in.read(chunk))!=-1) {
                if (buf.size()+count>8*1024*1024) throw new IOException("返回的列表过大，请缩小搜索范围。");
                buf.write(chunk,0,count);
            }
            return new JSONObject(buf.toString("UTF-8"));
        } catch (JSONException e) {
            throw new IOException("请检查电脑上的拾页局域网版本。",e);
        }
    }

    private InputStream body(HttpsURLConnection connection) throws IOException {
        try {
            int response=connection.getResponseCode();
            if (response==200 || response==206) return connection.getInputStream();
            if (response==401) OfflineStore.clear(context);
            JSONObject error=json(connection.getErrorStream());
            throw new ResponseError(response,error.optString("message","读取失败，请重试。"));
        } catch (SSLException error) {
            throw new IOException("无法验证这台 Mac，请核对地址与配套安装包。",error);
        } catch (ConnectException | NoRouteToHostException | SocketTimeoutException error) {
            throw new IOException("连接超时或电脑离线，请检查 Wi-Fi、电脑地址和共享窗口。",error);
        }
    }

    private JSONObject request(String host,String path,String token,String code) throws IOException {
        HttpsURLConnection c=connection(host,path,token,code);
        try { return json(body(c)); }
        finally { c.disconnect(); }
    }

    void pair(String host,String code) throws IOException {
        String value=token();
        if (code.isEmpty() && !value.isEmpty()) {
            request(host,"/v1/items?offset=0",value,null);
        } else {
            if (!code.matches("[0-9]{6}")) throw new IOException("请输入 Mac 上的六位数字。");
            value=request(host,"/v1/pair","",code).optString("token","");
            if (!value.matches("[a-zA-Z0-9_-]{43}")) throw new IOException("配对信息不完整。");
        }
        if (Thread.currentThread().isInterrupted()) throw new InterruptedIOException("已取消连接");
        if (!value.equals(token())) OfflineStore.clear(context);
        if (!prefs.edit().putString("host",host).putString("token",value).commit())
            throw new IOException("无法保存配对，请检查设备空间。");
    }

    Page list(String q,String kind,String collectionId,int offset) throws IOException {
        String filter="/v1/items?q="+Uri.encode(q)+"&kind="+Uri.encode(kind)+"&collection="+Uri.encode(collectionId);
        JSONObject data=autoGet(filter+"&offset="+offset);
        Page page=new Page();
        try {
            String version=data.getString("revision");
            page.canUpload=data.optBoolean("canUpload",false);
            page.revision=version;
            synchronized (this) {
                if (Thread.currentThread().isInterrupted()) throw new InterruptedIOException("已取消");
                if (offset>0 && filter.equals(lastFilter) && !revision.equals(version)) {
                    // UI treats an empty later page as a signal to reset the pagination.
                    return page;
                }
                revision=version;
                lastFilter=filter;
            }
            page.total=data.getInt("total");
            JSONArray labels=data.getJSONArray("collections");
            for (int i=0;i<labels.length();i++) {
                JSONObject c=labels.getJSONObject(i);
                page.collections.put(c.getString("id"),c.getString("name"));
            }
            JSONArray files=data.getJSONArray("files");
            for (int i=0;i<files.length();i++) {
                JSONObject f=files.getJSONObject(i);
                Pack.Record r=new Pack.Record();
                r.id=f.getString("id");
                r.name=f.getString("name");
                r.sha=f.getString("sha");
                r.size=f.getLong("size");
                r.kind=f.getString("kind");
                r.starred=f.optInt("starred");
                r.addedAt=f.optString("added_at");
                JSONArray tags=f.getJSONArray("tags");
                for (int j=0;j<tags.length();j++) r.tags+=(j==0 ? "" : "\u0001")+tags.getString(j);
                JSONArray shelves=f.getJSONArray("collections");
                for (int j=0;j<shelves.length();j++) r.shelves.add(shelves.getString(j));
                page.files.add(r);
            }
        } catch (JSONException e) {
            throw new IOException("资料目录格式有误。",e);
        }
        return page;
    }

    private static String itemPath(String action, Pack.Record record) throws IOException {
        if (!record.id.matches("[0-9a-f]{32}") || !record.sha.matches("[0-9a-f]{64}"))
            throw new IOException("文件版本无效。");
        return "/v1/"+action+"/"+record.id+"?sha="+record.sha;
    }

    byte[] range(Pack.Record file,long offset,int count) throws IOException {
        if (offset<0 || count<0 || count>2*1024*1024) throw new IOException("分段范围无效。");
        if (offset>=file.size || count==0) return new byte[0];
        int size=(int)Math.min(file.size-offset,(long)count);
        String span=offset+"-"+(offset+size-1);
        HttpsURLConnection c=connection(host(),itemPath("files",file),token(),null);
        try {
            c.setRequestProperty("Range","bytes="+span);
            try (InputStream in=body(c)) {
                if (c.getResponseCode()!=206 || !("bytes "+span+"/"+file.size).equals(c.getHeaderField("Content-Range"))
                        || size!=c.getContentLengthLong()) throw new IOException("电脑返回的分段不完整。");
                byte[] chunk=new byte[size];
                new java.io.DataInputStream(in).readFully(chunk);
                String hash=Pack.hex(Pack.newSha256().digest(chunk));
                if (!hash.equals(c.getHeaderField("X-Block-SHA256"))) throw new IOException("分段校验未通过。");
                return chunk;
            }
        } finally { c.disconnect(); }
    }

    JSONObject readState(Pack.Record file) throws IOException { return autoGet(itemPath("reading",file)); }
    JSONObject updateState(Pack.Record file,JSONObject change) throws IOException {
        HttpsURLConnection c=connection(host(),itemPath("reading",file),token(),null);
        try {
            byte[] payload=change.toString().getBytes(StandardCharsets.UTF_8);
            c.setRequestMethod("POST");
            c.setRequestProperty("Content-Type","application/json");
            c.setDoOutput(true);
            c.setFixedLengthStreamingMode(payload.length);
            try (OutputStream out=c.getOutputStream()) {out.write(payload);}
            return json(body(c));
        } finally { c.disconnect(); }
    }

    String upload(Uri uri,Pack.Progress progress) throws IOException {
        if (!"content".equals(uri.getScheme())) throw new IOException("请通过系统选择器选择文件。");
        String name="移动端资料";
        try (Cursor cursor=context.getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null)) {
            if (cursor!=null && cursor.moveToFirst() && !cursor.isNull(0)) name=cursor.getString(0);
        }
        if (!RemoteFiles.validName(name)) throw new IOException("文件名无法识别。");
        MessageDigest digest=Pack.newSha256();
        File stage=File.createTempFile("send-", ".part",context.getCacheDir());
        byte[] buffer=new byte[128*1024];
        try {
            progress.step(0,0,"正在准备 "+name);
            try (InputStream source=context.getContentResolver().openInputStream(uri);
                 FileOutputStream copy=new FileOutputStream(stage)) {
                if (source==null) throw new IOException("无法读取选择的文件。");
                int n;
                long size=0;
                while ((n=source.read(buffer))!=-1) {
                    checkCancelled(progress);
                    size+=n;
                    if (size>4L*1024*1024*1024) throw new IOException("一次最多上传 4 GiB。");
                    copy.write(buffer,0,n);
                    digest.update(buffer,0,n);
                }
            }
            checkCancelled(progress);
            HttpsURLConnection c=connection(host(),"/v1/upload",token(),null);
            try {
                c.setRequestMethod("POST");
                c.setReadTimeout(180000);
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type","application/octet-stream");
                c.setRequestProperty("X-Shiyue-Filename",Uri.encode(name));
                c.setRequestProperty("X-Shiyue-SHA256",Pack.hex(digest.digest()));
                c.setFixedLengthStreamingMode(stage.length());
                try (FileInputStream input=new FileInputStream(stage); OutputStream output=c.getOutputStream()) {
                    long sent=0;
                    int n;
                    while ((n=input.read(buffer))!=-1) {
                        checkCancelled(progress);
                        output.write(buffer,0,n);
                        sent+=n;
                        progress.step((int)(sent*100/Math.max(1,stage.length())),100,"正在传送到电脑");
                    }
                }
                return json(body(c)).optString("message","文件已发送到电脑。");
            } finally { c.disconnect(); }
        } finally { stage.delete(); }
    }

    private void checkCancelled(Pack.Progress progress) throws IOException {
        if (Thread.currentThread().isInterrupted() || progress.cancelled()) throw new InterruptedIOException("已取消");
    }

    File fetch(Pack.Record record, Pack.Progress progress) throws IOException {
        if (!record.id.matches("[0-9a-f]{32}") || !record.sha.matches("[0-9a-f]{64}") || record.size<0
                || !RemoteFiles.validName(record.name)) throw new IOException("文件信息无效。");
        File dir = new File(context.getCacheDir().getCanonicalFile(),"computer");
        if (!dir.isDirectory() && !dir.mkdirs() && !dir.isDirectory()) throw new IOException("无法创建临时目录。");
        if (record.size>dir.getUsableSpace()-16*1024*1024) throw new IOException("本机临时空间不足。");
        checkCancelled(progress);
        String id=UUID.randomUUID().toString();
        File temp=new File(dir,id+".part"), result=new File(dir,id+".bin");
        HttpsURLConnection c=connection(host(),"/v1/files/"+record.id+"?sha="+record.sha,token(),null);
        try {
            MessageDigest sha=Pack.newSha256();
            progress.step(0,0,"电脑正在校验原件…");
            long received=0;
            try (InputStream in=body(c); FileOutputStream out=new FileOutputStream(temp)) {
                if (c.getContentLengthLong()!=record.size) throw new IOException("资料大小已变化，请刷新。");
                int count;
                byte[] buf=new byte[128*1024];
                while ((count=in.read(buf))!=-1) {
                    checkCancelled(progress);
                    received+=count;
                    if (received>record.size) throw new IOException("返回长度超出预期。");
                    sha.update(buf,0,count);
                    out.write(buf,0,count);
                    progress.step((int)(100d*received/Math.max(record.size,1)),100,"正在读取电脑资料");
                }
            }
            checkCancelled(progress);
            if (received!=record.size || !Pack.hex(sha.digest()).equals(record.sha))
                throw new IOException("传输校验失败，请重试。");
            Files.move(temp.toPath(),result.toPath(),StandardCopyOption.ATOMIC_MOVE);
            return result;
        } finally {
            c.disconnect();
            temp.delete();
        }
    }
}

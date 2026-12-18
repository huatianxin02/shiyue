package local.shiyue.vault;

import android.media.MediaDataSource;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.ParcelFileDescriptor;
import android.os.ProxyFileDescriptorCallback;
import android.os.storage.StorageManager;
import android.system.ErrnoException;
import android.system.OsConstants;
import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.Map;

/** Seekable bounded memory cache shared by the PDF and video backends. */
final class RangeReader extends MediaDataSource {
    interface Fetch { byte[] read(long offset, int count) throws IOException; }
    private static final int BLOCK = 256 * 1024;
    private final long length;
    private final Fetch fetch;
    private final LinkedHashMap<Long, byte[]> blocks = new LinkedHashMap<Long, byte[]>(16, 0.75f, true) {
        @Override protected boolean removeEldestEntry(Map.Entry<Long, byte[]> entry) { return size() > 12; }
    };
    private volatile boolean closed;

    RangeReader(long length, Fetch fetch) { this.length = length; this.fetch = fetch; }
    @Override public long getSize() { return length; }
    @Override public void close() { closed = true; }

    @Override public synchronized int readAt(long position, byte[] dest, int offset, int size) throws IOException {
        if (closed) throw new IOException("阅读已结束");
        if (position < 0 || size < 0 || offset < 0 || offset > dest.length - size)
            throw new IOException("分段读取范围无效");
        if (size == 0) return 0;
        if (position >= length) return -1;
        int need = (int) Math.min((long)size, length - position);
        int copied = 0;
        while (copied < need) {
            if (closed) throw new IOException("阅读已结束");
            long at = position + copied;
            long start = at - at % BLOCK;
            byte[] data = blocks.get(start);
            if (data == null) {
                int wanted = (int) Math.min((long)BLOCK, length - start);
                data = fetch.read(start, wanted);
                if (closed || data == null || data.length != wanted) throw new IOException("分段读取中断，请重试");
                blocks.put(start, data);
            }
            int inside = (int) (at - start);
            int count = Math.min(need - copied, data.length - inside);
            System.arraycopy(data, inside, dest, offset + copied, count);
            copied += count;
        }
        return copied;
    }

    ParcelFileDescriptor pdfDescriptor(StorageManager storage) throws IOException {
        final HandlerThread io = new HandlerThread("shiyue-pdf-range");
        io.start();
        try {
            return storage.openProxyFileDescriptor(ParcelFileDescriptor.MODE_READ_ONLY, new ProxyFileDescriptorCallback() {
                @Override public long onGetSize() { return getSize(); }
                @Override public int onRead(long pos, int size, byte[] data) throws ErrnoException {
                    try { return Math.max(0, readAt(pos, data, 0, size)); }
                    catch (IOException e) { throw new ErrnoException("read", OsConstants.EIO, e); }
                }
                @Override public void onRelease() { close(); io.quitSafely(); }
            }, new Handler(io.getLooper()));
        } catch (IOException | RuntimeException e) {
            io.quitSafely();
            throw e;
        }
    }
}

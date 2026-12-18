package local.shiyue.vault;

import android.content.ContentResolver;
import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.UUID;

/** Copies one SAF selection into the same verified object library used by vaultpacks. */
final class LocalImport {
    private LocalImport() {}

    static boolean importDocument(Context context, Uri uri, Library library, Pack.Progress progress)
            throws IOException {
        if (uri == null || !ContentResolver.SCHEME_CONTENT.equals(uri.getScheme())) {
            throw new IOException("请选择可读取的文件");
        }
        checkCancelled(progress);
        ContentResolver resolver = context.getContentResolver();
        String name = "未命名文件";
        long expectedSize = -1;
        String[] columns = {OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE};
        try (Cursor cursor = resolver.query(uri, columns, null, null, null)) {
            if (cursor != null && cursor.moveToFirst()) {
                int nameColumn = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                int sizeColumn = cursor.getColumnIndex(OpenableColumns.SIZE);
                if (nameColumn >= 0 && !cursor.isNull(nameColumn)) {
                    String candidate = cursor.getString(nameColumn).trim().replaceAll("[/\\\\\\p{Cntrl}]", "_");
                    if (!candidate.isEmpty() && !candidate.equals(".") && !candidate.equals("..")) {
                        name = candidate;
                    }
                }
                if (sizeColumn >= 0 && !cursor.isNull(sizeColumn)) expectedSize = cursor.getLong(sizeColumn);
            }
        }
        if (Pack.characterCount(name) > 1000) throw new IOException("文件名过长，请缩短后再导入");
        String mime = OpenWith.mimeOf(name);
        if ("application/octet-stream".equals(mime)) mime = resolver.getType(uri);
        Pack.Record record = new Pack.Record();
        record.name = name;
        record.kind = mime != null && mime.startsWith("image/") ? "image"
                : mime != null && mime.startsWith("video/") ? "video" : "document";
        record.source = "平板导入";
        record.id = UUID.randomUUID().toString().replace("-", "");
        record.addedAt = Instant.now().toString();

        File staged = File.createTempFile("local-import-", ".part", context.getCacheDir());
        try {
            MessageDigest digest = Pack.newSha256();
            try (InputStream in = resolver.openInputStream(uri);
                 FileOutputStream out = new FileOutputStream(staged)) {
                if (in == null) throw new IOException("文件提供方未返回内容");
                byte[] buffer = new byte[64 * 1024];
                int lastPercent = -1;
                int count;
                while ((count = in.read(buffer)) != -1) {
                    checkCancelled(progress);
                    out.write(buffer, 0, count);
                    digest.update(buffer, 0, count);
                    record.size += count;
                    if (progress != null && expectedSize > 0) {
                        int percent = (int) Math.min(99d, 100d * record.size / expectedSize);
                        if (percent != lastPercent) {
                            progress.step(percent, 100, "正在导入 " + name);
                            lastPercent = percent;
                        }
                    }
                }
                out.getFD().sync();
            }
            if (expectedSize >= 0 && record.size != expectedSize) {
                throw new IOException("读取长度与文件信息不符，请重新选择文件");
            }
            record.sha = Pack.hex(digest.digest());
            checkCancelled(progress);
            return publish(staged, record, library, progress);
        } finally {
            staged.delete();
        }
    }

    private static boolean publish(File staged, Pack.Record record, Library library, Pack.Progress progress)
            throws IOException {
        File target = library.objectPath(record.sha);
        File parent = target.getParentFile();
        if (!parent.isDirectory() && !parent.mkdirs() && !parent.isDirectory()) {
            throw new IOException("无法创建资料存储目录");
        }
        boolean moved = false;
        library.beginImport();
        try {
            checkCancelled(progress);
            boolean added = library.merge(record);
            // Rename the complete stream, even for duplicates: this also repairs a damaged object.
            Files.move(staged.toPath(), target.toPath(),
                    StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
            moved = true;
            library.commitImport();
            return added;
        } catch (IOException | RuntimeException failure) {
            library.rollbackImport();
            if (moved) {
                try { library.discardUnusedObject(record.sha); }
                catch (RuntimeException cleanup) { failure.addSuppressed(cleanup); }
            }
            throw failure;
        }
    }

    private static void checkCancelled(Pack.Progress progress) throws Pack.CancelledException {
        if (progress != null && progress.cancelled()) throw new Pack.CancelledException();
    }
}

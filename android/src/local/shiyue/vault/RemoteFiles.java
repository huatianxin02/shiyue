package local.shiyue.vault;

import android.content.Context;

import java.io.File;
import java.io.IOException;
import java.util.HashSet;
import java.util.Set;
import java.util.regex.Pattern;

/** The downloader gives each completed read its own name in private app cache. */
final class RemoteFiles {
    private static final Pattern TOKEN = Pattern.compile(
            "(?:[0-9a-f]{32}|[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\\.bin");
    private static final long RETENTION = 24L * 60 * 60 * 1000;
    private static final Set<String> open = new HashSet<>();

    private RemoteFiles() {}

    static File resolve(Context context, String token) {
        if (token == null || !TOKEN.matcher(token).matches()) return null;
        try {
            File dir = new File(context.getCacheDir().getCanonicalFile(), "computer");
            File file = new File(dir, token);
            return file.equals(file.getCanonicalFile()) && file.isFile() ? file : null;
        } catch (IOException e) {
            return null;
        }
    }

    static synchronized boolean shareable(File file) {
        return file != null && (open.contains(file.getName())
                || file.lastModified() >= System.currentTimeMillis() - RETENTION);
    }

    static synchronized void opened(File file) {
        open.add(file.getName());
    }

    static synchronized void closed(File file, boolean delete) {
        open.remove(file.getName());
        if (delete) file.delete();
    }

    static synchronized void prune(Context context) {
        File[] files = new File(context.getCacheDir(), "computer").listFiles();
        if (files == null) return;
        for (File item : files) {
            if (item.getName().matches("[0-9a-f-]{36}\\.part") && item.lastModified() < System.currentTimeMillis()-RETENTION) {
                item.delete();
                continue;
            }
            File file = resolve(context, item.getName());
            if (file != null && !shareable(file)) file.delete();
        }
    }

    static boolean validName(String name) {
        return name != null && !name.trim().isEmpty() && !".".equals(name) && !"..".equals(name)
                && name.codePointCount(0, name.length()) <= 1000
                && !name.matches("(?s).*[\\x00-\\x1f\\x7f/\\\\].*");
    }
}

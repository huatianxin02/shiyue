package local.shiyue.vault;

import android.content.Context;
import android.net.wifi.WifiManager;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.os.Build;
import android.util.Log;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.os.SystemClock;
import java.io.IOException;
import java.io.InterruptedIOException;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentLinkedQueue;

/** Discovery carries only a nonce. Each candidate must still present the pinned Mac certificate. */
final class LanDiscovery implements NsdManager.DiscoveryListener {
    private final ConcurrentLinkedQueue<String> candidates=new ConcurrentLinkedQueue<>();
    private final NsdManager manager;
    private final Context context;
    private final WifiManager wifi;
    private static final String LOG = "ShiyueDiscovery";
    private volatile boolean done;

    LanDiscovery(Context context) {
        this.context=context.getApplicationContext();
        wifi=(WifiManager)this.context.getSystemService(Context.WIFI_SERVICE);
        manager=(NsdManager)context.getSystemService(Context.NSD_SERVICE);
    }

    String find(MacClient client) throws IOException {
        boolean listening=false;
        WifiManager.MulticastLock lock=null;
        if (wifi!=null) {
            try {
                lock=wifi.createMulticastLock("shiyue-discovery");
                lock.setReferenceCounted(false);
                lock.acquire();
            } catch (RuntimeException ignored) { lock=null; }
        }
        try {
            if (manager!=null) {
                try {
                    manager.discoverServices("_shiyue._tcp",NsdManager.PROTOCOL_DNS_SD,this);
                    listening=true;
                } catch (RuntimeException ignored) { }
            }
            String nonce=UUID.randomUUID().toString().replace("-","");
            String answer="SHIYUE2!"+nonce;
            byte[] probe=("SHIYUE2?"+nonce).getBytes(StandardCharsets.US_ASCII);
            Set<InetAddress> targets=new HashSet<>();
            targets.add(InetAddress.getByName("255.255.255.255"));
            try {
                for (NetworkInterface nic:Collections.list(NetworkInterface.getNetworkInterfaces())) {
                    if (nic.isLoopback() || !nic.isUp()) continue;
                    for (InterfaceAddress a:nic.getInterfaceAddresses()) {
                        if (a.getBroadcast()!=null && a.getAddress().isSiteLocalAddress()) targets.add(a.getBroadcast());
                    }
                }
            } catch (IOException | SecurityException ignored) { }
            Set<String> tried=new HashSet<>();
            long deadline=SystemClock.elapsedRealtime()+4100;
            long sendAt=0;
            Thread dns=new Thread(new Runnable() {
                @Override public void run() {
                    try {
                        for (InetAddress a:InetAddress.getAllByName("shiyue-home.local")) {
                            if (!done && a instanceof Inet4Address && a.isSiteLocalAddress())
                                candidates.add(a.getHostAddress());
                        }
                    } catch (IOException ignored) { }
                }
            },"ShiyueLocalName");
            dns.start();
            try (DatagramSocket socket=new DatagramSocket()) {
                ConnectivityManager cm=(ConnectivityManager)context.getSystemService(Context.CONNECTIVITY_SERVICE);
                if (cm!=null) {
                    for (Network network:cm.getAllNetworks()) {
                        NetworkCapabilities caps=cm.getNetworkCapabilities(network);
                        if (caps!=null && caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
                                && !caps.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) {
                            try {network.bindSocket(socket);} catch (IOException ignored) { }
                            break;
                        }
                    }
                }
                socket.setBroadcast(true);
                socket.setSoTimeout(180);
                while (SystemClock.elapsedRealtime()<deadline) {
                    if (Thread.currentThread().isInterrupted()) throw new InterruptedIOException("已取消查找");
                    if (SystemClock.elapsedRealtime()>=sendAt) {
                        for (InetAddress target:targets) {
                            try {socket.send(new DatagramPacket(probe,probe.length,target,39282));}
                            catch (IOException ignored) { }
                        }
                        sendAt=SystemClock.elapsedRealtime()+1050;
                    }
                    DatagramPacket reply=new DatagramPacket(new byte[96],96);
                    try {
                        socket.receive(reply);
                        if (reply.getPort()==39282 && answer.equals(new String(reply.getData(),0,reply.getLength(),StandardCharsets.US_ASCII)))
                            candidates.add(reply.getAddress().getHostAddress());
                    } catch (SocketTimeoutException ignored) { }
                    String ip;
                    while ((ip=candidates.poll())!=null && tried.size()<6) {
                        if (tried.add(ip) && client.isMac(ip)) {
                            Log.i(LOG,"Verified a LAN advertisement");
                            return ip;
                        }
                    }
                }
            }
            // A router can block multicast and broadcast. Revalidate the last paired address, too.
            if (client.paired() && client.isMac(client.host())) {
                Log.i(LOG,"Verified saved peer on isolated network");
                return client.host();
            }
            throw new IOException("未发现配套电脑。请开启 Mac 共享，或手动输入电脑地址。");
        } finally {
            done=true;
            if (lock!=null && lock.isHeld()) lock.release();
            if (listening) {
                try {manager.stopServiceDiscovery(this);} catch (RuntimeException ignored) { }
            }
        }
    }
    @Override public void onServiceFound(NsdServiceInfo info) {
        if (done) return;
        try {
            manager.resolveService(info,new NsdManager.ResolveListener() {
                @Override public void onResolveFailed(NsdServiceInfo service,int error) { }
                @Override public void onServiceResolved(NsdServiceInfo service) {
                    if (done || service.getPort()!=39280) return;
                    if (Build.VERSION.SDK_INT>=34) {
                        for (InetAddress addr : service.getHostAddresses())
                            if (addr instanceof Inet4Address) candidates.add(addr.getHostAddress());
                    } else if (service.getHost() instanceof Inet4Address) {
                        candidates.add(service.getHost().getHostAddress());
                    }
                }
            });
        } catch (RuntimeException ignored) { }
    }
    @Override public void onServiceLost(NsdServiceInfo service) { }
    @Override public void onStartDiscoveryFailed(String type,int reason) { }
    @Override public void onStopDiscoveryFailed(String type,int reason) { }
    @Override public void onDiscoveryStarted(String type) { }
    @Override public void onDiscoveryStopped(String type) { }
}

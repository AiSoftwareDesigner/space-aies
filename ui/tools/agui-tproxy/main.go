package main

import (
	"bytes"
	"encoding/binary"
	"flag"
	"fmt"
	"io"
	"log"
	"net"
	"os"
	"os/signal"
	"path/filepath"
	"sync"
	"syscall"
	"time"
	"unsafe"
)

const soOriginalDst = 80 // Linux IPv4 SO_ORIGINAL_DST

func main() {
	if len(os.Args) < 2 {
		log.Fatalf("usage: %s <relay|netns> [flags]", os.Args[0])
	}
	sub := os.Args[1]
	switch sub {
	case "relay":
		runRelay(os.Args[2:])
	case "netns":
		runNetns(os.Args[2:])
	default:
		log.Fatalf("unknown subcommand %q (expected relay|netns)", sub)
	}
}

func runRelay(args []string) {
	fs := flag.NewFlagSet("relay", flag.ExitOnError)
	sockPath := fs.String("sock", "", "unix socket path to listen on")
	target := fs.String("target", "", "host:port upstream (e.g. 127.0.0.1:17901)")
	_ = fs.Parse(args)
	if *sockPath == "" || *target == "" {
		log.Fatal("relay requires --sock and --target")
	}

	if err := os.MkdirAll(filepath.Dir(*sockPath), 0o755); err != nil {
		log.Fatalf("mkdir sock dir: %v", err)
	}
	_ = os.Remove(*sockPath)
	ln, err := net.Listen("unix", *sockPath)
	if err != nil {
		log.Fatalf("listen unix %s: %v", *sockPath, err)
	}
	_ = os.Chmod(*sockPath, 0o600)
	defer func() {
		_ = ln.Close()
		_ = os.Remove(*sockPath)
	}()

	sigCh := make(chan os.Signal, 1)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	go func() {
		<-sigCh
		_ = ln.Close()
	}()

	log.Printf("agui-tproxy relay listening %s -> %s", *sockPath, *target)
	for {
		c, err := ln.Accept()
		if err != nil {
			return
		}
		go func(cli net.Conn) {
			defer cli.Close()
			up, err := net.DialTimeout("tcp", *target, 8*time.Second)
			if err != nil {
				return
			}
			defer up.Close()
			pipeBidirectional(cli, up)
		}(c)
	}
}

func runNetns(args []string) {
	fs := flag.NewFlagSet("netns", flag.ExitOnError)
	sockPath := fs.String("sock", "", "host unix socket path for upstream Clash mixed port")
	tproxyPort := fs.Int("tproxy-port", 12345, "local transparent TCP redirect port")
	dnsPort := fs.Int("dns-port", 1053, "local DNS UDP/TCP redirect port")
	mixedPort := fs.Int("mixed-port", 7890, "local mixed HTTP/SOCKS5 port for Android http_proxy")
	dnsUpstream := fs.String("dns-upstream", "8.8.8.8:53", "upstream TCP DNS resolver via SOCKS5")
	_ = fs.Parse(args)
	if *sockPath == "" {
		log.Fatal("netns requires --sock")
	}

	var wg sync.WaitGroup
	errCh := make(chan error, 4)

	// 1. Mixed HTTP/SOCKS5 forwarder on 127.0.0.1:mixedPort
	if *mixedPort > 0 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ln, err := net.Listen("tcp", fmt.Sprintf("127.0.0.1:%d", *mixedPort))
			if err != nil {
				errCh <- fmt.Errorf("mixed listen: %w", err)
				return
			}
			defer ln.Close()
			for {
				c, err := ln.Accept()
				if err != nil {
					return
				}
				go handleDirectUnixRelay(c, *sockPath)
			}
		}()
	}

	// 2. Transparent TCP redirect listener on 0.0.0.0:tproxyPort (SO_ORIGINAL_DST -> SOCKS5)
	if *tproxyPort > 0 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ln, err := net.Listen("tcp4", fmt.Sprintf("0.0.0.0:%d", *tproxyPort))
			if err != nil {
				errCh <- fmt.Errorf("tproxy listen: %w", err)
				return
			}
			defer ln.Close()
			for {
				c, err := ln.Accept()
				if err != nil {
					return
				}
				go handleTransparentTCP(c, *sockPath, *tproxyPort)
			}
		}()
	}

	// 3. UDP DNS redirect listener on 127.0.0.1:dnsPort -> SOCKS5 TCP DNS
	if *dnsPort > 0 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			pc, err := net.ListenPacket("udp4", fmt.Sprintf("127.0.0.1:%d", *dnsPort))
			if err != nil {
				errCh <- fmt.Errorf("dns udp listen: %w", err)
				return
			}
			defer pc.Close()
			buf := make([]byte, 4096)
			for {
				n, addr, err := pc.ReadFrom(buf)
				if err != nil {
					return
				}
				pkt := make([]byte, n)
				copy(pkt, buf[:n])
				go handleDNSUDP(pc, addr, pkt, *sockPath, *dnsUpstream)
			}
		}()

		// Also TCP DNS on 127.0.0.1:dnsPort
		wg.Add(1)
		go func() {
			defer wg.Done()
			ln, err := net.Listen("tcp4", fmt.Sprintf("127.0.0.1:%d", *dnsPort))
			if err != nil {
				errCh <- fmt.Errorf("dns tcp listen: %w", err)
				return
			}
			defer ln.Close()
			for {
				c, err := ln.Accept()
				if err != nil {
					return
				}
				go handleDNSTCP(c, *sockPath, *dnsUpstream)
			}
		}()
	}

	log.Printf("agui-tproxy netns started (sock=%s tproxy=%d dns=%d mixed=%d)", *sockPath, *tproxyPort, *dnsPort, *mixedPort)
	select {
	case err := <-errCh:
		log.Fatalf("listener failed: %v", err)
	}
}

func handleDirectUnixRelay(cli net.Conn, sockPath string) {
	defer cli.Close()
	up, err := net.DialTimeout("unix", sockPath, 6*time.Second)
	if err != nil {
		return
	}
	defer up.Close()
	pipeBidirectional(cli, up)
}

func getOriginalDstIPv4(conn net.Conn) (net.IP, int, error) {
	tc, ok := conn.(*net.TCPConn)
	if !ok {
		return nil, 0, fmt.Errorf("not tcp conn")
	}
	raw, err := tc.SyscallConn()
	if err != nil {
		return nil, 0, err
	}
	type sockaddrIn struct {
		Family uint16
		Port   uint16
		Addr   [4]byte
		Zero   [8]byte
	}
	var sa sockaddrIn
	var sysErr error
	err = raw.Control(func(fd uintptr) {
		slen := uint32(unsafe.Sizeof(sa))
		_, _, errno := syscall.Syscall6(
			syscall.SYS_GETSOCKOPT,
			fd,
			uintptr(syscall.IPPROTO_IP),
			uintptr(soOriginalDst),
			uintptr(unsafe.Pointer(&sa)),
			uintptr(unsafe.Pointer(&slen)),
			0,
		)
		if errno != 0 {
			sysErr = errno
		}
	})
	if err != nil {
		return nil, 0, err
	}
	if sysErr != nil {
		return nil, 0, sysErr
	}
	port := int(binary.BigEndian.Uint16((*[2]byte)(unsafe.Pointer(&sa.Port))[:]))
	ip := net.IPv4(sa.Addr[0], sa.Addr[1], sa.Addr[2], sa.Addr[3])
	return ip, port, nil
}

func dialSocks5OverUnix(sockPath string, dstIP net.IP, dstPort int) (net.Conn, error) {
	up, err := net.DialTimeout("unix", sockPath, 6*time.Second)
	if err != nil {
		return nil, err
	}
	_ = up.SetDeadline(time.Now().Add(8 * time.Second))
	// Greeting: SOCKS5, 1 auth method, No Auth (0x00)
	if _, err := up.Write([]byte{0x05, 0x01, 0x00}); err != nil {
		_ = up.Close()
		return nil, err
	}
	var authResp [2]byte
	if _, err := io.ReadFull(up, authResp[:]); err != nil || authResp[0] != 0x05 || authResp[1] != 0x00 {
		_ = up.Close()
		return nil, fmt.Errorf("socks5 auth failed: %v (%x)", err, authResp)
	}

	var req bytes.Buffer
	req.Write([]byte{0x05, 0x01, 0x00})
	if ip4 := dstIP.To4(); ip4 != nil {
		req.WriteByte(0x01)
		req.Write(ip4)
	} else {
		ip16 := dstIP.To16()
		if ip16 == nil {
			_ = up.Close()
			return nil, fmt.Errorf("invalid target ip")
		}
		req.WriteByte(0x04)
		req.Write(ip16)
	}
	var pbuf [2]byte
	binary.BigEndian.PutUint16(pbuf[:], uint16(dstPort))
	req.Write(pbuf[:])

	if _, err := up.Write(req.Bytes()); err != nil {
		_ = up.Close()
		return nil, err
	}
	var hdr [4]byte
	if _, err := io.ReadFull(up, hdr[:]); err != nil {
		_ = up.Close()
		return nil, err
	}
	if hdr[0] != 0x05 || hdr[1] != 0x00 {
		_ = up.Close()
		return nil, fmt.Errorf("socks5 connect error code=%d", hdr[1])
	}
	switch hdr[3] {
	case 0x01:
		var skip [6]byte
		if _, err := io.ReadFull(up, skip[:]); err != nil {
			_ = up.Close()
			return nil, err
		}
	case 0x04:
		var skip [18]byte
		if _, err := io.ReadFull(up, skip[:]); err != nil {
			_ = up.Close()
			return nil, err
		}
	case 0x03:
		var l [1]byte
		if _, err := io.ReadFull(up, l[:]); err != nil {
			_ = up.Close()
			return nil, err
		}
		skip := make([]byte, int(l[0])+2)
		if _, err := io.ReadFull(up, skip); err != nil {
			_ = up.Close()
			return nil, err
		}
	}
	_ = up.SetDeadline(time.Time{})
	return up, nil
}

func handleTransparentTCP(cli net.Conn, sockPath string, selfPort int) {
	defer cli.Close()
	ip, port, err := getOriginalDstIPv4(cli)
	if err != nil || port <= 0 {
		return
	}
	if ip.IsLoopback() && port == selfPort {
		return
	}
	up, err := dialSocks5OverUnix(sockPath, ip, port)
	if err != nil {
		return
	}
	defer up.Close()
	pipeBidirectional(cli, up)
}

func handleDNSUDP(pc net.PacketConn, addr net.Addr, pkt []byte, sockPath, dnsUpstream string) {
	host, portStr, err := net.SplitHostPort(dnsUpstream)
	if err != nil {
		return
	}
	ip := net.ParseIP(host)
	var port int
	fmt.Sscanf(portStr, "%d", &port)
	if ip == nil || port <= 0 {
		return
	}
	up, err := dialSocks5OverUnix(sockPath, ip, port)
	if err != nil {
		return
	}
	defer up.Close()
	_ = up.SetDeadline(time.Now().Add(6 * time.Second))

	var msg bytes.Buffer
	var lp [2]byte
	binary.BigEndian.PutUint16(lp[:], uint16(len(pkt)))
	msg.Write(lp[:])
	msg.Write(pkt)
	if _, err := up.Write(msg.Bytes()); err != nil {
		return
	}
	if _, err := io.ReadFull(up, lp[:]); err != nil {
		return
	}
	rlen := int(binary.BigEndian.Uint16(lp[:]))
	if rlen <= 0 || rlen > 65535 {
		return
	}
	resp := make([]byte, rlen)
	if _, err := io.ReadFull(up, resp); err != nil {
		return
	}
	_, _ = pc.WriteTo(resp, addr)
}

func handleDNSTCP(cli net.Conn, sockPath, dnsUpstream string) {
	defer cli.Close()
	host, portStr, err := net.SplitHostPort(dnsUpstream)
	if err != nil {
		return
	}
	ip := net.ParseIP(host)
	var port int
	fmt.Sscanf(portStr, "%d", &port)
	if ip == nil || port <= 0 {
		return
	}
	up, err := dialSocks5OverUnix(sockPath, ip, port)
	if err != nil {
		return
	}
	defer up.Close()
	pipeBidirectional(cli, up)
}

func pipeBidirectional(a, b net.Conn) {
	var wg sync.WaitGroup
	wg.Add(2)
	cp := func(dst, src net.Conn) {
		defer wg.Done()
		_, _ = io.Copy(dst, src)
		if cw, ok := dst.(interface{ CloseWrite() error }); ok {
			_ = cw.CloseWrite()
		}
	}
	go cp(a, b)
	go cp(b, a)
	wg.Wait()
}

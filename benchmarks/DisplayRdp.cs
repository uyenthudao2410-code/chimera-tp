// Windows benchmark adapter for the Microsoft RDP control installed on the test PC.
// The only server is a single-use loopback pipe. No OS keyboard or desktop capture.
using System;
using System.Collections.Concurrent;
using System.ComponentModel;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Imaging;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;
using System.Windows.Forms;
using AxMSTSCLib;
using MSTSCLib;

internal sealed class DisplayRdp : Form
{
    [DllImport("user32.dll")]
    private static extern bool PrintWindow(IntPtr hwnd, IntPtr dc, uint flags);

    [DllImport("user32.dll")]
    private static extern bool SetProcessDPIAware();

    [DllImport("winmm.dll")]
    private static extern uint timeBeginPeriod(uint period);

    [DllImport("winmm.dll")]
    private static extern uint timeEndPeriod(uint period);

    private const int WidthPx = 1366;
    private const int HeightPx = 768;
    private const int CaptureFullContent = 2;
    private readonly AxMsRdpClient11NotSafeForScripting client = new AxMsRdpClient11NotSafeForScripting();
    private readonly Stopwatch clock = new Stopwatch();
    private readonly ConcurrentQueue<string> commands = new ConcurrentQueue<string>();
    private readonly Bitmap marker = new Bitmap(304, 72, PixelFormat.Format32bppRgb);
    private IMsRdpClientNonScriptable5 keyboard;
    private bool finished;
    private bool connected;
    private bool seenFirst;
    private bool closing;
    private int lastCode = -1;
    private int reads;
    private readonly int pollMs;
    private long readTicks;
    private int invalid;
    private int invalidAfterFirst;

    protected override bool ShowWithoutActivation { get { return true; } }

    private DisplayRdp(int interval)
    {
        pollMs = interval;
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.None;
        StartPosition = FormStartPosition.Manual;
        Location = new Point(SystemInformation.VirtualScreen.Left - WidthPx - 80, 0);
        ShowInTaskbar = false;
        ClientSize = new Size(WidthPx, HeightPx);
        ((ISupportInitialize)client).BeginInit();
        client.Dock = DockStyle.Fill;
        Controls.Add(client);
        ((ISupportInitialize)client).EndInit();
        client.OnConnected += (s, e) => { connected = true; Log("connected"); };
        client.OnLoginComplete += (s, e) => Log("login");
        client.OnDisconnected += (s, e) => { Log("disconnect " + e.discReason); finished = true; };
        client.OnFatalError += (s, e) => { Log("fatal " + e.errorCode); finished = true; };
        client.OnLogonError += (s, e) => Log("logon_event " + e.lError);
    }

    private double Milliseconds()
    {
        return clock.ElapsedTicks * 1000.0 / Stopwatch.Frequency;
    }

    private void Log(string text)
    {
        Console.WriteLine("{0:F3} {1}", Milliseconds(), text);
    }

    private void ConnectGuest(int port, string token, string renderer)
    {
        client.Server = "127.0.0.1";
        client.UserName = "displaytest";
        client.DesktopWidth = WidthPx;
        client.DesktopHeight = HeightPx;
        client.ColorDepth = 32;
        var settings = client.AdvancedSettings9;
        settings.RDPPort = port;
        // Private guest has a throwaway self-signed certificate. SSH pins the host.
        settings.AuthenticationLevel = 0;
        settings.EnableCredSspSupport = true;
        settings.RedirectDrives = false;
        settings.RedirectPrinters = false;
        settings.RedirectPorts = false;
        settings.RedirectClipboard = false;
        settings.RedirectSmartCards = false;
        settings.RedirectDevices = false;
        settings.RedirectPOSDevices = false;
        settings.AudioRedirectionMode = 2;
        settings.AudioCaptureRedirectionMode = false;
        settings.EnableAutoReconnect = false;
        settings.NetworkConnectionType = 6;
        settings.SmartSizing = false;
        settings.GrabFocusOnConnect = false;
        settings.PublicMode = true;
        settings.singleConnectionTimeout = 10;
        settings.overallConnectionTimeout = 15;
        if (renderer == "software")
        {
            // Independent lab runs when the Windows console is powered off.
            // Preserve all protocol, network quality and geometry settings.
            var options = (IMsRdpExtendedSettings)client.GetOcx();
            object value = false;
            options.set_Property("RequestUseNewOutputPresenter", ref value);
            options.set_Property("EnableHardwareMode", ref value);
        }
        keyboard = (IMsRdpClientNonScriptable5)client.GetOcx();
        keyboard.AllowCredentialSaving = false;
        keyboard.PromptForCredentials = false;
        keyboard.AllowPromptingForCredentials = false;
        keyboard.PromptForCredsOnClient = false;
        keyboard.ClearTextPassword = token;
        clock.Start();
        Log("start");
        Log("renderer " + renderer);
        client.Connect();
    }

    private void Key(string letter)
    {
        int index = "asdvfr".IndexOf(letter, StringComparison.Ordinal);
        if (index < 0 || letter.Length != 1 || !seenFirst)
            throw new ArgumentException("unexpected guest command");
        int scan = new int[] { 0x1e, 0x1f, 0x20, 0x2f, 0x21, 0x13 }[index];
        // This installed control accepts hardware scan codes. The benchmark
        // rejects a sample when the expected symbol did not reach the guest.
        int data = scan;
        bool up = false;
        Log("key " + letter);
        keyboard.SendKeys(1, ref up, ref data);
        up = true;
        data = scan;
        keyboard.SendKeys(1, ref up, ref data);
    }

    // Only the RDP control owned by this off-screen benchmark can receive
    // these messages. Never move the Windows cursor or type into a desktop.
    private delegate bool ChildCallback(IntPtr child, IntPtr state);

    [DllImport("user32.dll")]
    private static extern bool EnumChildWindows(IntPtr parent, ChildCallback callback, IntPtr state);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetClassName(IntPtr window, System.Text.StringBuilder name, int capacity);

    [DllImport("user32.dll")]
    private static extern uint GetWindowThreadProcessId(IntPtr window, out uint process);

    [DllImport("user32.dll")]
    private static extern bool ClientToScreen(IntPtr window, ref Point position);

    [DllImport("user32.dll")]
    private static extern bool GetClientRect(IntPtr window, out NativeRect rect);

    [StructLayout(LayoutKind.Sequential)]
    private struct NativeRect
    {
        public int Left, Top, Right, Bottom;
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr SendMessage(IntPtr window, uint message, IntPtr flags, IntPtr position);

    private int pointerIndex;
    private string pointerProfile;

    private IntPtr PointerWindow()
    {
        IntPtr match = IntPtr.Zero;
        int matches = 0;
        uint owner = (uint)Process.GetCurrentProcess().Id;
        var names = new System.Text.StringBuilder();
        EnumChildWindows(client.Handle, delegate(IntPtr child, IntPtr state)
        {
            uint process;
            GetWindowThreadProcessId(child, out process);
            if (process != owner) return true;
            var name = new System.Text.StringBuilder(128);
            NativeRect bounds;
            if (GetClassName(child, name, name.Capacity) == 0 || !GetClientRect(child, out bounds))
                return true;
            int w = bounds.Right - bounds.Left;
            int h = bounds.Bottom - bounds.Top;
            names.AppendFormat(" {0}:{1}x{2}", name, w, h);
            if (name.ToString() == "IHWindowClass" && w == WidthPx && h == HeightPx)
            {
                match = child;
                ++matches;
            }
            return true;
        }, IntPtr.Zero);
        if (matches != 1)
        {
            Log("unexpected_children" + names.ToString());
            throw new InvalidOperationException("missing RDP input child");
        }
        return match;
    }

    private static IntPtr Coordinates(Point point)
    {
        if (point.X < Int16.MinValue || point.X > Int16.MaxValue ||
            point.Y < Int16.MinValue || point.Y > Int16.MaxValue)
            throw new ArgumentOutOfRangeException("point");
        return new IntPtr((point.Y << 16) | (point.X & 65535));
    }

    private void TestPointer(string profile)
    {
        if ((profile != "portrait" && profile != "landscape") || !seenFirst || !connected ||
            client.Connected != 1 || client.Server != "127.0.0.1" || pointerIndex >= 20 ||
            (pointerProfile != null && pointerProfile != profile) ||
            lastCode != (pointerIndex <= 8 ? 0xa000 : 0xa400) + pointerIndex)
            throw new ArgumentException("unexpected pointer trial");
        pointerProfile = profile;
        bool portrait = profile == "portrait";
        bool tap = pointerIndex < 8;
        bool right = (pointerIndex & 1) == 0;
        // Fixed targets verified independently by the GTK receiver.
        Point target = tap
            ? new Point(portrait ? (right ? 799 : 567) : (right ? 759 : 610), 384)
            : (portrait ? new Point(683, 558) : new Point(684, 496));
        IntPtr window = PointerWindow();
        IntPtr coords = Coordinates(target);
        Point screen = target;
        if (!ClientToScreen(window, ref screen)) throw new InvalidOperationException("client geometry");
        Log(String.Format("pointer {0} {1} {2} {3}", tap ? 3 : 4, target.X, target.Y, tap ? 0 : -120));
        if (pointerIndex <= 8) SendMessage(window, 0x0200, IntPtr.Zero, coords);
        if (tap)
        {
            SendMessage(window, 0x0201, new IntPtr(1), coords);
            SendMessage(window, 0x0202, IntPtr.Zero, coords);
        }
        else
        {
            SendMessage(window, 0x020a, new IntPtr(-120 << 16), Coordinates(screen));
        }
        pointerIndex++;
    }

    // Continuous comparison uses the measured input cadence of the CDP
    // exercise. GTK advances one identical step per accepted wheel event.
    // No arbitrary HWND, target point, count, timing or delta may be supplied.
    private const int WheelCount = 47;
    private const double WheelGapMs = 19.0;
    private double wheelDue = Double.PositiveInfinity;
    private int positionSteps;

    private void StartWheel(string profile)
    {
        if ((profile != "wheel-portrait" && profile != "wheel-landscape") ||
            !connected || client.Connected != 1 || client.Server != "127.0.0.1" ||
            pointerProfile != null || pointerIndex != 0 || !seenFirst || lastCode != 0xa000)
            throw new ArgumentException("unexpected wheel trial");
        pointerProfile = profile;
        // A fresh headless Mutter seat can warp the first pointer to x=0.
        // Prime two distinct positions across input cycles before the first
        // wheel event. GTK still checks the actual target of every command.
        positionSteps = 2;
        wheelDue = Milliseconds();
    }

    private void WheelStep()
    {
        if (!connected || client.Connected != 1 || client.Server != "127.0.0.1" ||
            (pointerProfile != "wheel-portrait" && pointerProfile != "wheel-landscape") ||
            pointerIndex >= WheelCount || !seenFirst ||
            (lastCode != 0xa000 && (lastCode <= 0xa400 || lastCode > 0xa400 + pointerIndex)))
            throw new InvalidOperationException("wheel trial lost its private guest");
        Point target = pointerProfile == "wheel-portrait" ? new Point(683, 645) : new Point(684, 552);
        IntPtr window = PointerWindow();
        Point screen = target;
        if (!ClientToScreen(window, ref screen)) throw new InvalidOperationException("client geometry");
        if (positionSteps > 0)
        {
            if (--positionSteps > 0) target.X -= 12;
            SendMessage(window, 0x0200, IntPtr.Zero, Coordinates(target));
            wheelDue = Milliseconds() + 90;
            return;
        }
        Log(String.Format("pointer 4 {0} {1} -120", target.X, target.Y));
        SendMessage(window, 0x020a, new IntPtr(-120 << 16), Coordinates(screen));
        ++pointerIndex;
        // Keep the sampling loop active throughout. Never emit a catch-up burst.
        wheelDue = pointerIndex == WheelCount
            ? Double.PositiveInfinity : Math.Max(Milliseconds() + 14, wheelDue + WheelGapMs);
    }

    private bool ReadControl(Bitmap target)
    {
        using (var g = Graphics.FromImage(target))
        {
            IntPtr dc = g.GetHdc();
            try { return PrintWindow(client.Handle, dc, CaptureFullContent); }
            finally { g.ReleaseHdc(dc); }
        }
    }

    private int Marker()
    {
        if (!ReadControl(marker)) return -1;
        int code = 0;
        for (int bit = 0; bit < 16; bit++)
        {
            int x = 40 + bit * 16;
            int first = marker.GetPixel(x, 40).G;
            int second = marker.GetPixel(x, 56).G;
            if (first > 173 && second < 82) code |= 1 << bit;
            else if (!(first < 82 && second > 173)) return -1;
        }
        return ((code & 0xf000) == 0xa000 || (code & 0xfc00) == 0xb000) ? code : -1;
    }

    private void Snapshot()
    {
        using (var frame = new Bitmap(WidthPx, HeightPx, PixelFormat.Format32bppRgb))
        {
            if (!ReadControl(frame)) { Log("snapshot_failed"); return; }
            // Only the private benchmark control is read. Return through the pipe.
            using (var data = new System.IO.MemoryStream())
            {
                frame.Save(data, ImageFormat.Png);
                Log("png " + Convert.ToBase64String(data.ToArray()));
            }
        }
    }

    private void RunTrial()
    {
        var reader = new Thread(() =>
        {
            string line;
            while ((line = Console.ReadLine()) != null)
                commands.Enqueue(line);
            commands.Enqueue("end");
        });
        reader.IsBackground = true;
        reader.Start();
        double next = 0;
        double lastNegative = 0;
        while (!finished && Milliseconds() < 92000)
        {
            Application.DoEvents();
            string command;
            if (commands.TryDequeue(out command))
            {
                if (command == "end") break;
                if (command == "snapshot") Snapshot();
                else if (command == "portrait" || command == "landscape") TestPointer(command);
                else if (command == "wheel-portrait" || command == "wheel-landscape") StartWheel(command);
                else Key(command);
            }
            if (Milliseconds() >= wheelDue) WheelStep();
            if (connected && Milliseconds() >= next)
            {
                double sampleStart = Milliseconds();
                long before = clock.ElapsedTicks;
                int value = Marker();
                readTicks += clock.ElapsedTicks - before;
                reads++;
                if (value < 0)
                {
                    invalid++;
                    if (seenFirst) invalidAfterFirst++;
                }
                if (value != -1 && value != lastCode)
                {
                    if (!seenFirst && value != 0xa000) continue;
                    seenFirst = true;
                    Log(String.Format("frame {0} {1:F3}", value, lastNegative));
                    lastCode = value;
                }
                if (value != -1) lastNegative = sampleStart;
                next = sampleStart + pollMs;
            }
            if (!seenFirst && Milliseconds() > 16500)
            {
                Log("no_marker");
                if (connected) Snapshot();
                break;
            }
            Thread.Sleep(1);
        }
        Log(String.Format("reads {0} invalid {1} capture_ms {2:F2} poll_ms {3} invalid_live {4}", reads, invalid,
            readTicks * 1000.0 / Stopwatch.Frequency, pollMs, invalidAfterFirst));
    }

    private void Stop()
    {
        if (closing) return;
        closing = true;
        if (client.Connected == 1) client.Disconnect();
        var timer = Stopwatch.StartNew();
        while (!finished && timer.ElapsedMilliseconds < 700)
        {
            Application.DoEvents();
            Thread.Sleep(10);
        }
        marker.Dispose();
        Close();
    }

    [STAThread]
    public static int Main(string[] args)
    {
        CultureInfo.CurrentCulture = CultureInfo.InvariantCulture;
        int port;
        string renderer = args.Length >= 2 ? args[1] : "default";
        int pollMs = 12;
        if (args.Length < 1 || args.Length > 3 ||
            (args.Length == 3 && !Int32.TryParse(args[2], out pollMs)) ||
            (pollMs != 4 && pollMs != 8 && pollMs != 12) ||
            (renderer != "default" && renderer != "software") ||
            !Int32.TryParse(args[0], out port) || port < 1024 || port > 65535)
            return 2;
        string token = Console.ReadLine();
        if (token == null || !Regex.IsMatch(token, "^[0-9a-f]{36}$")) return 2;
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        try
        {
            using (var app = new DisplayRdp(pollMs))
            {
                app.Show();
                Application.DoEvents();
                try
                {
                    app.ConnectGuest(port, token, renderer);
                    token = null;
                    bool hires = timeBeginPeriod(1) == 0;
                    try { app.RunTrial(); }
                    finally { if (hires) timeEndPeriod(1); }
                }
                finally { app.Stop(); }
                return app.seenFirst ? 0 : 3;
            }
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("{0}: 0x{1:X8} {2}", ex.GetType().Name, ex.HResult, ex.StackTrace);
            return 4;
        }
    }
}

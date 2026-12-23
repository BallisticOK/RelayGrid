using System;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Effects;
using System.Windows.Media.Imaging;
using System.Windows.Shapes;
using System.Windows.Threading;

// The full-screen loading screen. The launcher writes lines to its input:
//   text|...   tip|...   progress|0..1   game|PID   done|PID   ask|title|text|yes|no  (answers yes or no)
// It fades out on "done", and closes at once when its input ends or on Esc.
//
// Pictures, when present: GTA6-Direct-art\background.(jpg|png) and logo.png beside the exe, or the game's own
// xbs_splash.png. Without any, it shows a sunset gradient. No artwork is part of this repository.
class Splash : Window {
    [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] static extern int GetWindowThreadProcessId(IntPtr h, out int pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);

    static readonly string[] Tips = {
        "Your saves are sent to your sync servers when you quit. Wait for \"Progress saved\" before you turn the PC off.",
        "Syncing is paused while you play, so nothing gets in the way of the game.",
        "Open RelayGrid in the pause menu to see your servers, your PCs and the latest changes.",
    };
    static readonly FontFamily Face = new FontFamily("Bahnschrift, Segoe UI");

    readonly double W, H, u;  // u: 1/1080 of the height
    readonly Grid root = new Grid();
    readonly TextBlock status, tip;
    readonly Rectangle bar;
    readonly StackPanel bottom;
    Border question;
    int game, tipAt;
    bool ownTip, seen, closing;

    static Color Rgb(int v, double a = 1) { return Color.FromArgb((byte)(a * 255), (byte)(v >> 16), (byte)(v >> 8), (byte)v); }

    public static int Run(string dir, string[] cli) {
        var app = new Application();
        Timeline.DesiredFrameRateProperty.OverrideMetadata(typeof(Timeline), new FrameworkPropertyMetadata(30));  // leaves the rest to the loading game
        double w = SystemParameters.PrimaryScreenWidth, h = SystemParameters.PrimaryScreenHeight;
        bool shot = cli.Length > 4 && cli[1] == "--shot";  // --splash --shot FILE WIDTH HEIGHT: a picture of it, for checking the design
        if (shot) { w = int.Parse(cli[3]); h = int.Parse(cli[4]); }
        var s = new Splash(dir, w, h);
        if (shot) { s.Left = -20000; s.Topmost = false; s.ShowInTaskbar = s.ShowActivated = false; }
        s.Show();
        if (!shot) s.Activate();
        new Thread(() => s.Listen(shot ? cli[2] : null)) { IsBackground = true }.Start();
        app.Run();
        return 0;
    }

    static BitmapImage Picture(string file, int height) {
        try {
            if (!File.Exists(file)) return null;
            var b = new BitmapImage();
            b.BeginInit(); b.UriSource = new Uri(file); b.CacheOption = BitmapCacheOption.OnLoad; b.DecodePixelHeight = height; b.EndInit(); b.Freeze();
            return b;
        } catch { return null; }
    }

    static TextBlock Words(double size, Color c, FontWeight weight) {
        return new TextBlock { FontFamily = Face, FontSize = size, FontWeight = weight, Foreground = new SolidColorBrush(c), TextWrapping = TextWrapping.Wrap,
            Effect = new DropShadowEffect { BlurRadius = 12, ShadowDepth = 0, Opacity = .7 } };
    }

    Splash(string dir, double w, double h) {
        W = w; H = h; u = h / 1080;
        Title = "Grand Theft Auto VI"; WindowStyle = WindowStyle.None; ResizeMode = ResizeMode.NoResize; Topmost = true;
        Left = Top = 0; Width = w; Height = h; Background = new SolidColorBrush(Rgb(0x12061f)); Cursor = Cursors.None;
        root.ClipToBounds = true; root.Width = w; root.Height = h; Content = root;

        string art = System.IO.Path.Combine(dir, "GTA6-Direct-art");
        double dpi = 1;
        using (var src = new HwndSource(new HwndSourceParameters())) dpi = src.CompositionTarget.TransformToDevice.M22;
        int px = (int)(h * dpi);
        BitmapImage back = Picture(System.IO.Path.Combine(art, "background.jpg"), px) ?? Picture(System.IO.Path.Combine(art, "background.png"), px);
        bool own = back != null;
        if (!own) back = Picture(System.IO.Path.GetFullPath(System.IO.Path.Combine(dir, @"..\..\game\xbs_splash.png")), px);
        var slow = new Duration(TimeSpan.FromSeconds(45));
        if (back != null) {
            double k = Math.Max(w / back.PixelWidth, h / back.PixelHeight) * 1.03, iw = back.PixelWidth * k, ih = back.PixelHeight * k;
            var canvas = new Canvas();
            var img = new Image { Source = back, Width = iw, Height = ih, Stretch = Stretch.Fill };
            Canvas.SetTop(img, (h - ih) / 2);
            canvas.Children.Add(img); root.Children.Add(canvas);
            // A slow move along the picture; the people in the Steam artwork are right of the middle.
            double room = iw - w, from = own ? .56 : .3, to = own ? .69 : .7;
            img.RenderTransform = new TranslateTransform();
            img.RenderTransform.BeginAnimation(TranslateTransform.XProperty, new DoubleAnimation(-room * from, -room * to, slow) { EasingFunction = new SineEase { EasingMode = EasingMode.EaseOut } });
        } else {
            root.Background = new LinearGradientBrush(new GradientStopCollection { new GradientStop(Rgb(0x2b2a78), 0), new GradientStop(Rgb(0xb33a9c), .55), new GradientStop(Rgb(0xff9a52), 1) }, 90);
        }
        root.Children.Add(new Rectangle { Fill = new LinearGradientBrush(Rgb(0x12061f, 0), Rgb(0x12061f, .94), 90), Height = 460 * u, VerticalAlignment = VerticalAlignment.Bottom });
        if (own || back == null) {
            root.Children.Add(new Rectangle { Fill = new LinearGradientBrush(Rgb(0x12061f, .6), Rgb(0x12061f, 0), 0), Width = w * .5, HorizontalAlignment = HorizontalAlignment.Left });
            BitmapImage logo = Picture(System.IO.Path.Combine(art, "logo.png"), (int)(px * .4));
            FrameworkElement mark = logo != null ? (FrameworkElement)new Image { Source = logo, Height = 370 * u } : Words(92 * u, Colors.White, FontWeights.Bold);
            if (logo == null) ((TextBlock)mark).Text = "Grand\nTheft\nAuto VI";
            else mark.Effect = new DropShadowEffect { BlurRadius = 50 * u, ShadowDepth = 0, Opacity = .55, Color = Rgb(0x12061f) };
            mark.HorizontalAlignment = HorizontalAlignment.Left; mark.VerticalAlignment = VerticalAlignment.Top; mark.Margin = new Thickness(84 * u, 80 * u, 0, 0);
            root.Children.Add(mark);
        }

        bottom = new StackPanel { VerticalAlignment = VerticalAlignment.Bottom, HorizontalAlignment = HorizontalAlignment.Left, Margin = new Thickness(84 * u, 0, 0, 74 * u), Width = Math.Min(980 * u, w * .62) };
        status = Words(40 * u, Colors.White, FontWeights.SemiBold); status.Text = "Loading";
        tip = Words(23 * u, Rgb(0xe3d6ee), FontWeights.Normal); tip.Margin = new Thickness(0, 10 * u, 0, 0); tip.Text = Tips[0]; tip.MinHeight = 58 * u;
        bottom.Children.Add(status); bottom.Children.Add(tip); root.Children.Add(bottom);

        // the turning ring at the bottom right
        double d = 58 * u;
        var ring = new Grid { Width = d, Height = d, HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Bottom, Margin = new Thickness(0, 0, 84 * u, 92 * u) };
        ring.Children.Add(new Ellipse { Stroke = new SolidColorBrush(Rgb(0xffffff, .18)), StrokeThickness = 6 * u });
        var arc = new Ellipse { Stroke = new LinearGradientBrush(Rgb(0xff5fae), Rgb(0xffb057), 45), StrokeThickness = 6 * u, StrokeDashCap = PenLineCap.Round,
            StrokeDashArray = new DoubleCollection { 7, 100 }, RenderTransformOrigin = new Point(.5, .5), RenderTransform = new RotateTransform() };
        ring.Children.Add(arc); root.Children.Add(ring);
        arc.RenderTransform.BeginAnimation(RotateTransform.AngleProperty, new DoubleAnimation(0, 360, TimeSpan.FromSeconds(1.1)) { RepeatBehavior = RepeatBehavior.Forever });

        root.Children.Add(new Rectangle { Fill = new SolidColorBrush(Rgb(0xffffff, .14)), Height = 6 * u, VerticalAlignment = VerticalAlignment.Bottom });
        bar = new Rectangle { Fill = new LinearGradientBrush(new GradientStopCollection { new GradientStop(Rgb(0x7a4dff), 0), new GradientStop(Rgb(0xff5fae), .5), new GradientStop(Rgb(0xffb057), 1) }, 0),
            Height = 6 * u, Width = 0, HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Bottom };
        root.Children.Add(bar);

        root.Opacity = 0;
        root.BeginAnimation(OpacityProperty, new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(450)));
        KeyDown += (s, e) => { if (e.Key == Key.Escape && question == null) FadeOut(); };
        var watch = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(300) };
        watch.Tick += (s, e) => StayPolite();
        watch.Start();
        var next = new DispatcherTimer { Interval = TimeSpan.FromSeconds(8) };
        next.Tick += (s, e) => { if (!ownTip) SetTip(Tips[++tipAt % Tips.Length]); };
        next.Start();
    }

    // In front of the game's empty window, but never in front of an error message or a program the player switched to.
    void StayPolite() {
        if (closing || Left < -10000) return;
        IntPtr h = GetForegroundWindow();
        int pid; GetWindowThreadProcessId(h, out pid);
        bool ours = pid == Process.GetCurrentProcess().Id || (game != 0 && pid == game);
        if (ours) seen = true;
        var name = new StringBuilder(64); GetClassName(h, name, 64);
        bool front = !seen || (ours && name.ToString() != "#32770");
        if (Topmost != front) Topmost = front;
    }

    void SetTip(string s) {
        var a = new DoubleAnimation(1, 0, TimeSpan.FromMilliseconds(250));
        a.Completed += (x, e) => { tip.Text = s; tip.BeginAnimation(OpacityProperty, new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(350))); };
        tip.BeginAnimation(OpacityProperty, a);
    }

    // Glides to the new value, then creeps on a little so that it never looks stuck.
    void SetProgress(double v) {
        v = Math.Max(0, Math.Min(1, v));
        double to = W * v, on = v >= 1 ? to : Math.Min(W * .985, to + W * .12);
        if (to < bar.ActualWidth) to = bar.ActualWidth;
        var a = new DoubleAnimationUsingKeyFrames();
        a.KeyFrames.Add(new EasingDoubleKeyFrame(to, KeyTime.FromTimeSpan(TimeSpan.FromSeconds(.7)), new CubicEase()));
        if (on > to) a.KeyFrames.Add(new EasingDoubleKeyFrame(on, KeyTime.FromTimeSpan(TimeSpan.FromSeconds(14)), new QuadraticEase()));
        bar.BeginAnimation(WidthProperty, a);
    }

    Button Choice(string text, bool main, string answer) {
        var b = new Button { Content = text, FontFamily = Face, FontSize = 24 * u, FontWeight = FontWeights.SemiBold, Padding = new Thickness(30 * u, 12 * u, 30 * u, 13 * u), Margin = new Thickness(0, 0, 16 * u, 0),
            Foreground = main ? new SolidColorBrush(Rgb(0x1d0b2e)) : Brushes.White, Background = main ? Brushes.White : new SolidColorBrush(Rgb(0xffffff, .16)), BorderThickness = new Thickness(0), IsCancel = !main };
        b.Click += (s, e) => {
            Console.Out.WriteLine(answer); Console.Out.Flush();
            root.Children.Remove(question); question = null; bottom.Visibility = Visibility.Visible; Cursor = Cursors.None;
            if (answer == "no") FadeOut();
        };
        return b;
    }

    void Ask(string[] q) {
        var box = new StackPanel { Width = 760 * u };
        var head = Words(46 * u, Colors.White, FontWeights.Bold); head.Text = q[1];
        var body = Words(25 * u, Rgb(0xe3d6ee), FontWeights.Normal); body.Text = q[2]; body.Margin = new Thickness(0, 14 * u, 0, 30 * u);
        var row = new StackPanel { Orientation = Orientation.Horizontal };
        Button yes = Choice(q[3], false, "yes"), no = Choice(q[4], true, "no");  // quitting is the safe answer
        yes.IsCancel = false; no.IsCancel = true; no.IsDefault = true;
        row.Children.Add(yes); row.Children.Add(no);
        box.Children.Add(head); box.Children.Add(body); box.Children.Add(row);
        question = new Border { Child = box, Background = new SolidColorBrush(Rgb(0x1d0b2e, .95)), BorderBrush = new LinearGradientBrush(Rgb(0xff5fae), Rgb(0xffb057), 0), BorderThickness = new Thickness(0, 4 * u, 0, 0),
            Padding = new Thickness(52 * u, 42 * u, 52 * u, 46 * u), HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
        bottom.Visibility = Visibility.Hidden; Cursor = Cursors.Arrow;
        root.Children.Add(question);
        Activate(); no.Focus();
    }

    void FadeOut() {
        if (closing) return;
        closing = true;
        if (game != 0) try {  // this window has the focus, so it may pass it on
            using (var p = Process.GetProcessById(game)) if (p.MainWindowHandle != IntPtr.Zero) SetForegroundWindow(p.MainWindowHandle);
        } catch { }
        var a = new DoubleAnimation(0, TimeSpan.FromMilliseconds(500));
        a.Completed += (s, e) => Application.Current.Shutdown();
        root.BeginAnimation(OpacityProperty, a);
    }


    void Do(string line) {
        string[] q = line.Split('|');
        double v;
        switch (q[0]) {
            case "text": status.Text = q[1]; break;
            case "tip": ownTip = true; SetTip(q[1]); break;
            case "progress": if (double.TryParse(q[1], NumberStyles.Float, CultureInfo.InvariantCulture, out v)) SetProgress(v); break;
            case "game": game = int.Parse(q[1]); if (ownTip) { ownTip = false; SetTip(Tips[1]); } break;
            case "ask": if (q.Length == 5) Ask(q); break;
            case "done": SetProgress(1); FadeOut(); break;
        }
    }

    void Listen(string shot) {
        using (var r = new StreamReader(Console.OpenStandardInput(), new UTF8Encoding(false))) {
            string line;
            while ((line = r.ReadLine()) != null) { string l = line; try { Dispatcher.Invoke((Action)(() => Do(l))); } catch { } }
        }
        if (shot != null) {
            Thread.Sleep(2500);
            Dispatcher.Invoke((Action)(() => {
                var b = new RenderTargetBitmap((int)W, (int)H, 96, 96, PixelFormats.Pbgra32); b.Render(root);
                var e = new PngBitmapEncoder(); e.Frames.Add(BitmapFrame.Create(b));
                using (var f = File.Create(shot)) e.Save(f);
            }));
        }
        Dispatcher.BeginInvoke((Action)(() => { if (!closing) { closing = true; Application.Current.Shutdown(); } }));
    }
}

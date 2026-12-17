using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

static class Program
{
    [STAThread]
    static void Main()
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string pythonw = Path.Combine(baseDir, ".venv", "Scripts", "pythonw.exe");
        if (!File.Exists(pythonw))
        {
            MessageBox.Show(
                "Не найдено окружение .venv. Запусти install.bat для установки.",
                "Voice Transcriber",
                MessageBoxButtons.OK,
                MessageBoxIcon.Warning
            );
            return;
        }

        var psi = new ProcessStartInfo
        {
            FileName = pythonw,
            Arguments = "-m app.main",
            WorkingDirectory = baseDir,
            UseShellExecute = false,
            CreateNoWindow = true
        };
        Process.Start(psi);
    }
}

using System;
using System.Diagnostics;
using System.IO;

internal static class ProjectOpenSize
{
    internal static bool NeedsPreflight(string project, string blender)
    {
        try
        {
            using (var file = File.Open(project, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
            {
                if (file.Length >= 4L * 1024 * 1024 * 1024)
                    return true;
                using (var header = new BinaryReader(file))
                    if (file.Length < 4 || header.ReadUInt32() != 0xFD2FB528u)
                        return false;
            }
            string helper = Path.Combine(Path.GetDirectoryName(blender), "blend-inspect.exe");
            if (!File.Exists(helper))
                return false;
            using (var query = Process.Start(new ProcessStartInfo
            {
                FileName = helper,
                Arguments = "--needs-preflight \"" + project + "\"",
                UseShellExecute = false,
                CreateNoWindow = true,
            }))
            {
                if (query.WaitForExit(2000))
                    return query.ExitCode == 10;
                query.Kill();
            }
        }
        catch (IOException) { }
        catch (UnauthorizedAccessException) { }
        catch (InvalidOperationException) { }
        catch (System.ComponentModel.Win32Exception) { }
        return false;
    }
}

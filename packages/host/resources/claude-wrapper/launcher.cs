// Duet Claude wrapper launcher for Windows (DUE069).
//
// The Claude Code extension for VS Code starts this executable directly (no shell) as
// claudeCode.claudeProcessWrapper, passing the bundled claude binary and its arguments.
// Duet Host compiles this file with csc.exe from the .NET Framework that ships with
// Windows on every backend deploy, after replacing the two path placeholders below with
// the venv interpreter and the wrapper release script (see core/claudeWrapper.ts).
//
// What it does:
// - takes the raw command line (GetCommandLineW) and drops its own name; the rest is passed
//   on byte for byte, never re-parsed or re-quoted;
// - if python.exe and the release script exist, starts
//   "<python> -I -S <release script> <rest>"; otherwise, or if that process cannot be
//   created, starts <rest> itself, which is claude with its original arguments;
// - the child is created suspended, put into a job object with
//   JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE and only then resumed, so it cannot start claude
//   outside the job; the job handle is not inheritable and stays open until this process
//   exits, so closing the chat tab ends the whole tree;
// - standard handles are inherited (STARTF_USESTDHANDLES), the working folder and the
//   environment are unchanged, and the exit code is the child's;
// - if the job cannot be created or assigned, it goes on and writes a warning to stderr.
// Once Python has started, claude is never started a second time: Python may already have
// started it.

using System;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;

internal static class DuetClaudeWrapperLauncher
{
    private const string PythonPath = "{{PYTHON_PATH}}";
    private const string ScriptPath = "{{SCRIPT_PATH}}";

    private const uint CREATE_SUSPENDED = 0x00000004;
    private const uint CREATE_UNICODE_ENVIRONMENT = 0x00000400;
    // The Claude extension starts the launcher hidden (Node windowsHide); a console
    // child would otherwise get a console window of its own.
    private const uint CREATE_NO_WINDOW = 0x08000000;
    private const int STARTF_USESTDHANDLES = 0x00000100;
    private const int STD_INPUT_HANDLE = -10;
    private const int STD_OUTPUT_HANDLE = -11;
    private const int STD_ERROR_HANDLE = -12;
    private const uint INFINITE = 0xFFFFFFFF;
    private const int JobObjectExtendedLimitInformation = 9;
    private const uint JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000;

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct STARTUPINFO
    {
        public int cb;
        public string lpReserved;
        public string lpDesktop;
        public string lpTitle;
        public int dwX;
        public int dwY;
        public int dwXSize;
        public int dwYSize;
        public int dwXCountChars;
        public int dwYCountChars;
        public int dwFillAttribute;
        public int dwFlags;
        public short wShowWindow;
        public short cbReserved2;
        public IntPtr lpReserved2;
        public IntPtr hStdInput;
        public IntPtr hStdOutput;
        public IntPtr hStdError;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROCESS_INFORMATION
    {
        public IntPtr hProcess;
        public IntPtr hThread;
        public int dwProcessId;
        public int dwThreadId;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_BASIC_LIMIT_INFORMATION
    {
        public long PerProcessUserTimeLimit;
        public long PerJobUserTimeLimit;
        public uint LimitFlags;
        public UIntPtr MinimumWorkingSetSize;
        public UIntPtr MaximumWorkingSetSize;
        public uint ActiveProcessLimit;
        public UIntPtr Affinity;
        public uint PriorityClass;
        public uint SchedulingClass;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct IO_COUNTERS
    {
        public ulong ReadOperationCount;
        public ulong WriteOperationCount;
        public ulong OtherOperationCount;
        public ulong ReadTransferCount;
        public ulong WriteTransferCount;
        public ulong OtherTransferCount;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct JOBOBJECT_EXTENDED_LIMIT_INFORMATION
    {
        public JOBOBJECT_BASIC_LIMIT_INFORMATION BasicLimitInformation;
        public IO_COUNTERS IoInfo;
        public UIntPtr ProcessMemoryLimit;
        public UIntPtr JobMemoryLimit;
        public UIntPtr PeakProcessMemoryUsed;
        public UIntPtr PeakJobMemoryUsed;
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)]
    private static extern IntPtr GetCommandLineW();

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr GetStdHandle(int nStdHandle);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern bool CreateProcessW(
        string lpApplicationName,
        StringBuilder lpCommandLine,
        IntPtr lpProcessAttributes,
        IntPtr lpThreadAttributes,
        bool bInheritHandles,
        uint dwCreationFlags,
        IntPtr lpEnvironment,
        string lpCurrentDirectory,
        ref STARTUPINFO lpStartupInfo,
        out PROCESS_INFORMATION lpProcessInformation);

    [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
    private static extern IntPtr CreateJobObjectW(IntPtr lpJobAttributes, string lpName);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(
        IntPtr hJob,
        int jobObjectInfoClass,
        ref JOBOBJECT_EXTENDED_LIMIT_INFORMATION lpJobObjectInfo,
        uint cbJobObjectInfoLength);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr hJob, IntPtr hProcess);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint ResumeThread(IntPtr hThread);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(IntPtr hHandle, uint dwMilliseconds);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetExitCodeProcess(IntPtr hProcess, out uint lpExitCode);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool TerminateProcess(IntPtr hProcess, uint uExitCode);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CloseHandle(IntPtr hObject);

    private static int Main()
    {
        string rest = DropProgramName(Marshal.PtrToStringUni(GetCommandLineW()) ?? "");

        if (File.Exists(PythonPath) && File.Exists(ScriptPath))
        {
            string pythonLine = Quote(PythonPath) + " -I -S " + Quote(ScriptPath);
            if (rest.Length > 0) pythonLine += " " + rest;
            int code;
            if (TryRun(PythonPath, pythonLine, out code)) return code;
            Warn("could not start the Duet wrapper, starting claude directly");
        }

        if (rest.Length == 0)
        {
            Warn("no program to start");
            return 1;
        }
        int claudeCode;
        if (TryRun(null, rest, out claudeCode)) return claudeCode;
        Warn("could not start claude: " + new Win32Exception(Marshal.GetLastWin32Error()).Message);
        return 1;
    }

    /// <summary>
    /// Returns the command line without its first word, by the rule Windows uses for the
    /// program name: a quoted name runs to the next quote, an unquoted one to the first
    /// space or tab; backslashes are not escapes there. Whitespace after it is dropped.
    /// </summary>
    internal static string DropProgramName(string commandLine)
    {
        int i = 0;
        if (commandLine.Length > 0 && commandLine[0] == '"')
        {
            int close = commandLine.IndexOf('"', 1);
            i = close < 0 ? commandLine.Length : close + 1;
        }
        else
        {
            while (i < commandLine.Length && commandLine[i] != ' ' && commandLine[i] != '\t') i++;
        }
        while (i < commandLine.Length && (commandLine[i] == ' ' || commandLine[i] == '\t')) i++;
        return commandLine.Substring(i);
    }

    /// <summary>Quotes one argument for CommandLineToArgvW and the C runtime.</summary>
    internal static string Quote(string arg)
    {
        if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '\n', '\v', '"' }) < 0) return arg;
        var sb = new StringBuilder("\"");
        int backslashes = 0;
        foreach (char c in arg)
        {
            if (c == '\\')
            {
                backslashes++;
                continue;
            }
            if (c == '"')
            {
                sb.Append('\\', backslashes * 2 + 1);
            }
            else
            {
                sb.Append('\\', backslashes);
            }
            backslashes = 0;
            sb.Append(c);
        }
        sb.Append('\\', backslashes * 2);
        sb.Append('"');
        return sb.ToString();
    }

    /// <summary>
    /// Starts the command line suspended, puts it into a kill-on-close job, resumes it and
    /// waits for it. False when the process could not be created.
    /// </summary>
    private static bool TryRun(string application, string commandLine, out int exitCode)
    {
        exitCode = 1;
        var si = new STARTUPINFO();
        si.cb = Marshal.SizeOf(typeof(STARTUPINFO));
        si.dwFlags = STARTF_USESTDHANDLES;
        si.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
        si.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
        si.hStdError = GetStdHandle(STD_ERROR_HANDLE);

        PROCESS_INFORMATION pi;
        // CreateProcessW may write into the command line buffer, so it gets a copy.
        var line = new StringBuilder(commandLine, commandLine.Length + 1);
        if (!CreateProcessW(application, line, IntPtr.Zero, IntPtr.Zero, true,
                CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW, IntPtr.Zero, null, ref si, out pi))
        {
            return false;
        }

        // The job handle is never closed explicitly: it closes when this process exits,
        // and the job then ends whatever the child left running.
        AttachToKillOnCloseJob(pi.hProcess);

        if (ResumeThread(pi.hThread) == 0xFFFFFFFF)
        {
            Warn("could not resume the child process");
            TerminateProcess(pi.hProcess, 1);
        }
        CloseHandle(pi.hThread);
        WaitForSingleObject(pi.hProcess, INFINITE);
        uint code;
        exitCode = GetExitCodeProcess(pi.hProcess, out code) ? unchecked((int)code) : 1;
        CloseHandle(pi.hProcess);
        return true;
    }

    private static void AttachToKillOnCloseJob(IntPtr process)
    {
        IntPtr job = CreateJobObjectW(IntPtr.Zero, null);
        if (job == IntPtr.Zero)
        {
            Warn("could not create a job object, the process tree may outlive the chat");
            return;
        }
        var info = new JOBOBJECT_EXTENDED_LIMIT_INFORMATION();
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        uint size = (uint)Marshal.SizeOf(typeof(JOBOBJECT_EXTENDED_LIMIT_INFORMATION));
        if (!SetInformationJobObject(job, JobObjectExtendedLimitInformation, ref info, size)
            || !AssignProcessToJobObject(job, process))
        {
            Warn("could not attach the child to a job object, the process tree may outlive the chat");
        }
    }

    private static void Warn(string message)
    {
        try
        {
            Console.Error.WriteLine("Duet claude-wrapper: " + message);
        }
        catch (IOException)
        {
            // No usable stderr: nothing else to report to.
        }
    }
}

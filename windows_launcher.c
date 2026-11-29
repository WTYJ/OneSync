#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>

#define PATH_CAPACITY 32768

static wchar_t folder[PATH_CAPACITY];
static wchar_t python[PATH_CAPACITY];
static wchar_t script[PATH_CAPACITY];
static wchar_t plugins[PATH_CAPACITY];
static wchar_t command[PATH_CAPACITY];

static BOOL append(wchar_t *out, const wchar_t *part)
{
    size_t offset = wcslen(out);
    size_t length = wcslen(part);
    if (length >= PATH_CAPACITY - offset)
        return FALSE;
    wmemcpy(out + offset, part, length + 1);
    return TRUE;
}

static BOOL regular_file(const wchar_t *path)
{
    DWORD attributes = GetFileAttributesW(path);
    return attributes != INVALID_FILE_ATTRIBUTES && !(attributes & FILE_ATTRIBUTE_DIRECTORY);
}

static int show_error(const wchar_t *text)
{
    MessageBoxW(NULL, text, L"一键同步无法启动", MB_OK | MB_ICONERROR);
    return 1;
}

static int show_system_error(void)
{
    DWORD code = GetLastError();
    wchar_t description[1024];
    if (FormatMessageW(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS,
                       NULL, code, 0, description, ARRAYSIZE(description), NULL))
        return show_error(description);
    return show_error(L"Windows 无法启动包内的运行程序。请完整解压压缩包后重试。");
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, wchar_t *arguments, int show)
{
    (void)instance;
    (void)previous;
    (void)show;

    DWORD length = GetModuleFileNameW(NULL, folder, PATH_CAPACITY);
    wchar_t *separator = length && length < PATH_CAPACITY ? wcsrchr(folder, L'\\') : NULL;
    if (separator == NULL)
        return show_error(L"无法找到一键同步所在的文件夹。");
    separator[1] = L'\0';

    if (!append(python, folder) || !append(python, L"runtime\\pythonw.exe") ||
        !append(script, folder) || !append(script, L"app\\sync_qt.py") ||
        !append(plugins, folder) || !append(plugins, L"runtime\\Lib\\site-packages\\PySide6\\plugins"))
        return show_error(L"程序路径太长。请把免安装包解压到路径较短的本机文件夹。");

    if (!regular_file(python) || !regular_file(script))
        return show_error(L"请完整解压免安装包，并从与 app、runtime 同一目录的 一键同步.exe 启动。");

    if (!SetEnvironmentVariableW(L"ONESYNC_PORTABLE", L"1") ||
        !SetEnvironmentVariableW(L"QT_PLUGIN_PATH", plugins))
        return show_system_error();

    if (!append(command, L"\"") || !append(command, python) || !append(command, L"\" -B \"") ||
        !append(command, script) || !append(command, L"\" ") || !append(command, arguments))
        return show_error(L"启动命令过长。");

    STARTUPINFOW startup = { .cb = sizeof(startup) };
    PROCESS_INFORMATION process = {0};
    if (!CreateProcessW(python, command, NULL, NULL, FALSE, 0, NULL, folder, &startup, &process))
        return show_system_error();
    CloseHandle(process.hThread);
    WaitForInputIdle(process.hProcess, 3000);
    DWORD status = 0;
    BOOL failed = WaitForSingleObject(process.hProcess, 0) == WAIT_OBJECT_0 &&
                  GetExitCodeProcess(process.hProcess, &status) && status != 0;
    CloseHandle(process.hProcess);
    if (failed)
        return show_error(L"包内的运行程序启动后退出。请按「使用说明.txt」中的命令查看启动错误。");
    return 0;
}

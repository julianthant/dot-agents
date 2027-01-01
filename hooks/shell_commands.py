"""Split a shell command line into the commands it runs."""

import re
import shlex


SEPARATORS = ";&|()\n`"
SHELL_QUOTED = r"'[^']*'|\"(?:\\[\s\S]|[^\"\\])*\""
SHELL_TOKENS = re.compile(
    rf"(?P<comment>\#[^\n]*)|(?P<redirect>&>>?|[0-9]*(?:<<<|<<-?|>>|<>|[<>][&|]?))"
    rf"|(?P<separator>[{re.escape(SEPARATORS)}])"
    rf"|(?P<word>(?:{SHELL_QUOTED}|\\[\s\S]|[^ \t\r<>'\"\\{re.escape(SEPARATORS)}])+)"
    r"|(?P<invalid>[^ \t\r])"
)
HEREDOC_TOKENS = re.compile(
    rf"""{SHELL_QUOTED}|\\[\s\S]|(?<![^ \t\n;&|()])\#[^\n]*|(?P<newline>\n)"""
    rf"""|(?<!<)<<(?!<)(?P<tabs>-?)[ \t]*(?P<delimiter>(?:{SHELL_QUOTED}|\\.|[^\\\s'"<>&;|()])+)"""
)
HEREDOC_EXPANSIONS = re.compile(r"""\\[\\$`]|\$\((?!\()([\s\S]*?)\)|`((?:\\.|[^`\\])*)`""")


def shell_source(command):
    pieces = []
    cursor = keep = 0
    pending = []
    while match := HEREDOC_TOKENS.search(command, cursor):
        cursor = match.end()
        if marker := match["delimiter"]:
            pending.append((shlex.split(marker)[0], marker, bool(match["tabs"])))
        elif match["newline"] and pending:
            pieces.append(command[keep:cursor])
            for delimiter, marker, strip_tabs in pending:
                closing = re.compile(r"^" + (r"\t*" if strip_tabs else "") + re.escape(delimiter) + r"$", re.M)
                end = closing.search(command, cursor)
                if end is None:
                    return command
                if marker == delimiter:
                    for expansion in HEREDOC_EXPANSIONS.finditer(command, cursor, end.start()):
                        if source := expansion[1] or expansion[2]:
                            pieces.extend((source, "\n"))
                cursor = min(end.end() + 1, len(command))
            pending.clear()
            keep = cursor
    pieces.append(command[keep:])
    return "".join(pieces)


def shell_commands(command):
    words = []
    redirect = False
    for token in SHELL_TOKENS.finditer(shell_source(command) + "\n"):
        if token["comment"]:
            continue
        if token["redirect"]:
            redirect = True
            continue
        if not token["separator"]:
            word, = shlex.split(token[0])
            if not redirect:
                words.append(word)
            redirect = False
            continue
        redirect = False
        while words and (words[0] in ("command", "exec", "env", "time", "!", "if", "elif",
                                      "then", "else", "do", "while", "until", "{")
                         or re.match(r"[A-Za-z_][A-Za-z_0-9]*=", words[0])):
            words.pop(0)
        if words:
            yield words
        words = []

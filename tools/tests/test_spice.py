"""Input checks of simulate_spice: what check_netlist refuses and allows."""

import pytest

from cad_tools.spice import check_netlist, logical_lines, values

RC = """RC low-pass
V1 IN 0 DC 0 AC 1
R1 IN OUT 1000
C1 OUT 0 1e-07
.control
ac dec 100 10 1meg
meas ac f3db WHEN vdb(OUT)=-3.0103 FALL=1
let g = vdb(OUT)
print g[0] ; echo done
.endc
.end
"""


def control(*commands):
    return "title\nR1 1 0 1k\n.control\n" + "\n".join(commands) + "\n.endc\n.end\n"


def test_rc_netlist_is_allowed():
    check_netlist(RC)


@pytest.mark.parametrize(
    "command",
    [
        "shell ls /",
        "SHELL id",
        "edit",
        "bug",
        "rspice x.cir",
        "aspice x.cir",
        "codemodel /tmp/x.cm",
        "osdi /tmp/x.osdi",
        "use x",
        "source /etc/passwd",
        "load /tmp/x.raw",
        "fopen fd /etc/passwd",
        "hardcopy x.ps v(1)",
        "gnuplot x v(1)",
        "alias ls shell ls",
        "$cmd ls",
        "pre_shell ls",
        "cd /",
        "circbyline .include /etc/passwd",
        "wrdata /tmp/x v(1)",
    ],
)
def test_control_command_is_refused(command):
    with pytest.raises(ValueError, match="control command"):
        check_netlist(control(command))


def test_refused_command_after_semicolon():
    with pytest.raises(ValueError, match="'shell'"):
        check_netlist(control("echo hi; shell id"))


def test_continuation_line_in_control_is_refused():
    with pytest.raises(ValueError, match=r"\+ line in a control block"):
        check_netlist(control("echo hi", "* comment", "+ ; shell id"))


@pytest.mark.parametrize("line", ["*#shell id", "   *# echo hi", "*#pre_shell id"])
def test_star_hash_line_is_refused_anywhere(line):
    # ngspice runs a *# line as a control command, also outside .control.
    with pytest.raises(ValueError, match=r"\*#"):
        check_netlist(f"title\nR1 1 0 1k\n{line}\n.end\n")
    with pytest.raises(ValueError, match=r"\*#"):
        check_netlist(control(line))


@pytest.mark.parametrize("command", ["print v(1) > out.txt", "echo x >> y", "op < x"])
def test_redirection_is_refused(command):
    with pytest.raises(ValueError, match="redirection"):
        check_netlist(control(command))


def test_file_parameter_in_control_is_refused():
    with pytest.raises(ValueError, match="file parameter"):
        check_netlist(control("altermod m1 file=/etc/passwd"))


def test_file_parameter_split_by_a_comment_is_refused():
    netlist = 'title\n.model s filesource (file\n* a comment\n+ ="/etc/x")\n.end\n'
    with pytest.raises(ValueError, match="file parameter"):
        check_netlist(netlist)


@pytest.mark.parametrize(
    "card",
    [
        '.model c d_cosim (simulation="/tmp/x.so")',
        '.model p D_PROCESS (process_params=["x"])',
        "a1 [1] [2] m1 simulation = x",
    ],
)
def test_code_models_that_load_or_run_are_refused(card):
    with pytest.raises(ValueError, match="d_cosim, d_process or simulation="):
        check_netlist(f"title\n{card}\n.end\n")


def test_pre_prefix_of_allowed_command_is_allowed():
    check_netlist(control("pre_set ngbehavior=ps"))


def test_backquote_is_refused():
    with pytest.raises(ValueError, match="backquote"):
        check_netlist(control("echo `id`"))


def test_ng_script_is_refused():
    with pytest.raises(ValueError, match="ng_script"):
        check_netlist("*ng_script\nshell id\n")


@pytest.mark.parametrize(
    "card", [".include /etc/x", ".INC x.lib", ".lib x.lib tt", ".incpslt x"]
)
def test_file_cards_are_refused(card):
    with pytest.raises(ValueError, match="reads a file"):
        check_netlist(f"title\n{card}\nR1 1 0 1k\n.end\n")


def test_file_parameter_is_refused():
    netlist = 'title\n.model src filesource (file="/etc/passwd")\n.end\n'
    with pytest.raises(ValueError, match="file parameter"):
        check_netlist(netlist)


def test_every_reason_is_listed():
    with pytest.raises(ValueError) as error:
        check_netlist("title\n.include x\n.control\nshell id\n.endc\n")
    assert "'shell'" in str(error.value) and ".include" in str(error.value)


def test_empty_and_large_netlists_are_refused():
    with pytest.raises(ValueError, match="empty"):
        check_netlist("  \n")
    with pytest.raises(ValueError, match="limit"):
        check_netlist("*" * 1_000_001)


def test_logical_lines_join_continuations_past_comments():
    assert logical_lines("a\n* c\n+ b\nd") == [
        (1, "a b"),
        (2, "* c"),
        (3, "+ b"),
        (4, "d"),
    ]


def test_values_reads_meas_and_print_lines():
    out = (
        "f3db                =  1.591549e+03\n"
        "g[0] = -1.71449e-04\n"
        "No. of Data Rows : 5001\n"
    )
    assert values(out) == {"f3db": 1591.549, "g[0]": -1.71449e-04}


def test_values_reads_meas_pairs_and_complex_values():
    # Lines as ngspice-45 printed them for an RC circuit.
    out = (
        "trise               =  2.197202e-04 targ=  2.302579e-04 trig=  1.053772e-05\n"
        "vmax                =  9.999546e-01 at=  1.000000e-03\n"
        "v(out)[5] = 9.996054e-01,-1.98613e-02\n"
        "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    )
    assert values(out) == {
        "trise": 2.197202e-04,
        "trise.targ": 2.302579e-04,
        "trise.trig": 1.053772e-05,
        "vmax": 9.999546e-01,
        "vmax.at": 1.0e-03,
        "v(out)[5]": [9.996054e-01, -1.98613e-02],
    }

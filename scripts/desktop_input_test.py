"""Synthetic native-input fixtures: never call Windows input APIs."""
import contextlib
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from desktop_input import NativeEditorInput, text_events, UNICODE, KEYUP, VK_SHIFT, VK_RETURN


class NativeTests(unittest.TestCase):
    def make(self):
        n = NativeEditorInput.__new__(NativeEditorInput)
        n.checkpoint = Mock()
        n.ui = SimpleNamespace(hwnd=7, root=Mock(), activate_window=Mock(), minimize_window=Mock(), assert_current=Mock(), value=Mock(return_value=''), is_empty=lambda x:not x)
        n.gui = Mock()
        n.gui.IsIconic.return_value = False
        n.gui.GetForegroundWindow.return_value = 7
        n.gui.GetCursorPos.return_value = (1, 2)
        n.user32 = Mock()
        n.wait_idle = Mock()
        return n

    def test_unicode_surrogates(self):
        events = text_events('ě🙂')
        self.assertEqual([x[1] for x in events[::2]], [0x11b, 0xd83d, 0xde42])
        self.assertTrue(all(x[2] == UNICODE for x in events[::2]))
        self.assertTrue(all(x[2] == UNICODE | KEYUP for x in events[1::2]))

    def test_newline_never_bare_enter(self):
        self.assertEqual(text_events('\n'), [(VK_SHIFT,0,0),(VK_RETURN,0,0),(VK_RETURN,0,KEYUP),(VK_SHIFT,0,KEYUP)])

    def test_partial_input_only_releases_accepted_keys(self):
        n = self.make()
        batches = []
        def send(count, values, size):
            batches.append([(v.data.ki.wVk,v.data.ki.wScan,v.data.ki.dwFlags) for v in values])
            return 2 if len(batches) == 1 else count
        n.user32.SendInput.side_effect = send
        with self.assertRaisesRegex(RuntimeError,'native_input_incomplete'):
            n.send(text_events('\n'))
        self.assertEqual(batches[1], [(VK_RETURN,0,KEYUP),(VK_SHIFT,0,KEYUP)])
        self.assertEqual(len(batches),2)

    def test_zero_input_is_not_retried(self):
        n=self.make()
        n.user32.SendInput.return_value=0
        with self.assertRaisesRegex(RuntimeError,'native_input_incomplete'):
            n.send(text_events('x'))
        self.assertEqual(n.user32.SendInput.call_count,1)

    def test_cancel_before_input(self):
        n=self.make()
        n.checkpoint.side_effect=RuntimeError('cancelled')
        with self.assertRaisesRegex(RuntimeError,'cancelled'):
            n.send(text_events('x'))
        n.user32.SendInput.assert_not_called()

    def test_idle_failure_prevents_focus(self):
        n=self.make()
        n.wait_idle.side_effect=RuntimeError('busy')
        editor=Mock()
        with self.assertRaisesRegex(RuntimeError,'busy'):
            with n.focused(editor,{}): pass
        editor.SetFocus.assert_not_called()

    def test_offscreen_prevents_focus(self):
        n=self.make()
        editor=Mock(IsEnabled=True,IsOffscreen=True)
        with self.assertRaisesRegex(RuntimeError,'editor_unavailable'):
            with n.focused(editor,{}): pass
        editor.SetFocus.assert_not_called()

    def test_unconfirmed_focus_never_yields(self):
        n=self.make()
        editor=Mock(IsEnabled=True,IsOffscreen=False,HasKeyboardFocus=False)
        with patch('desktop_input.time.monotonic',side_effect=[0,2]):
            with self.assertRaisesRegex(RuntimeError,'editor_focus_unconfirmed'):
                with n.focused(editor,{}): self.fail('yielded')

    def test_restores_previous_window(self):
        n=self.make()
        n.gui.GetForegroundWindow.return_value=9
        editor=Mock(IsEnabled=True,IsOffscreen=False,HasKeyboardFocus=True)
        editor.SetFocus.side_effect=lambda:setattr(n.gui.GetForegroundWindow,'return_value',7)
        with n.focused(editor,{}): pass
        n.gui.SetForegroundWindow.assert_called_once_with(9)

    def test_user_switch_is_not_undone(self):
        n=self.make()
        n.gui.GetForegroundWindow.return_value=9
        editor=Mock(IsEnabled=True,IsOffscreen=False,HasKeyboardFocus=True)
        editor.SetFocus.side_effect=lambda:setattr(n.gui.GetForegroundWindow,'return_value',7)
        with n.focused(editor,{}):
            n.gui.GetForegroundWindow.return_value=12
        n.gui.SetForegroundWindow.assert_not_called()

    def test_existing_draft_preserved(self):
        n=self.make()
        n.focused=lambda *a:contextlib.nullcontext()
        n.ui.value.return_value='user draft'
        n.send=Mock()
        with self.assertRaisesRegex(RuntimeError,'draft_present'):
            n.type_text(None,'new',{})
        n.send.assert_not_called()

    def test_enter_requires_exact_content(self):
        n=self.make()
        n.focused=lambda *a:contextlib.nullcontext()
        n.ui.value.return_value='changed'
        n.send=Mock()
        with self.assertRaisesRegex(RuntimeError,'draft_changed'):
            n.enter(None,'original',{})
        n.send.assert_not_called()

    def test_exact_native_readback(self):
        n=self.make()
        n.focused=lambda *a:contextlib.nullcontext()
        n.ui.value.side_effect=['','ě🙂']
        n.send=Mock()
        n.type_text(None,'ě🙂',{})
        n.send.assert_called_once_with(text_events('ě🙂'))


    def test_idle_state_unavailable_stops(self):
        n=self.make()
        n.user32.GetLastInputInfo.return_value=False
        with self.assertRaisesRegex(RuntimeError,'input_state_unavailable'):
            NativeEditorInput.wait_idle(n)
        n.user32.SendInput.assert_not_called()

    def test_held_modifier_blocks_even_when_idle(self):
        n=self.make()
        n.idle_seconds=1.5
        n.api=Mock()
        n.api.GetTickCount.return_value=5000
        n.api.GetAsyncKeyState.return_value=0x8000
        n.user32.GetLastInputInfo.return_value=True
        with patch('desktop_input.time.monotonic',side_effect=[0,0,31]), patch('desktop_input.time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'user_input_busy'):
                NativeEditorInput.wait_idle(n)
        n.user32.SendInput.assert_not_called()


    def test_background_focus_does_not_force_foreground_or_send(self):
        n=self.make()
        n.gui.GetForegroundWindow.return_value=9
        editor=Mock(IsEnabled=True,IsOffscreen=False,HasKeyboardFocus=True)
        n.send=Mock()
        with patch('desktop_input.time.monotonic',side_effect=[0,2]), patch('desktop_input.time.sleep'):
            with self.assertRaisesRegex(RuntimeError,'editor_focus_unconfirmed'):
                n.type_text(editor,'fixture',{})
        n.gui.SetForegroundWindow.assert_not_called()
        n.send.assert_not_called()

    def test_readback_failure_has_no_draft_text_in_error(self):
        n=self.make()
        n.focused=lambda *a:contextlib.nullcontext()
        n.ui.value.side_effect=['','private draft']
        n.send=Mock()
        editor=Mock(HasKeyboardFocus=True)
        with patch('desktop_input.time.monotonic',side_effect=[0,3]):
            with self.assertRaisesRegex(RuntimeError,'observed_utf16_units=13') as caught:
                n.type_text(editor,'fixture',{})
        self.assertNotIn('private draft',str(caught.exception))
        n.send.assert_called_once()


    def test_activation_refused_never_types(self):
        n=self.make()
        n.gui.GetForegroundWindow.return_value=9
        n.ui.activate_window.side_effect=RuntimeError('window_activation_refused')
        n.send=Mock()
        editor=Mock(IsEnabled=True,IsOffscreen=False)
        with self.assertRaisesRegex(RuntimeError,'window_activation_refused'):
            n.type_text(editor,'fixture',{})
        editor.SetFocus.assert_not_called()
        n.send.assert_not_called()


    def test_minimized_editor_is_restored_then_original_state_preserved(self):
        n=self.make()
        n.gui.GetForegroundWindow.return_value=9
        n.gui.IsIconic.return_value=True
        editor=Mock(IsEnabled=True,IsOffscreen=True,HasKeyboardFocus=True)
        def activate():
            editor.IsOffscreen=False
            n.gui.IsIconic.return_value=False
            n.gui.GetForegroundWindow.return_value=7
        n.ui.activate_window.side_effect=activate
        with n.focused(editor,{}): pass
        n.ui.activate_window.assert_called_once()
        n.gui.SetForegroundWindow.assert_called_once_with(9)
        n.ui.minimize_window.assert_called_once()

    def test_user_switch_does_not_minimize_the_restored_window(self):
        n=self.make()
        n.gui.GetForegroundWindow.return_value=9
        n.gui.IsIconic.return_value=True
        editor=Mock(IsEnabled=True,IsOffscreen=False,HasKeyboardFocus=True)
        def activate():
            n.gui.IsIconic.return_value=False
            n.gui.GetForegroundWindow.return_value=7
        n.ui.activate_window.side_effect=activate
        with n.focused(editor,{}):
            n.gui.GetForegroundWindow.return_value=12
        n.ui.minimize_window.assert_not_called()
        n.gui.SetForegroundWindow.assert_not_called()


    def test_button_invokes_once_and_does_not_send_keyboard_events(self):
        n=self.make()
        n.focused=lambda *a:contextlib.nullcontext()
        n.ui.value.side_effect=['fixture','']
        n.send=Mock()
        invoke=Mock()
        n.button(None,'fixture',{},invoke)
        invoke.assert_called_once()
        n.send.assert_not_called()

    def test_changed_draft_prevents_button_invocation(self):
        n=self.make()
        n.focused=lambda *a:contextlib.nullcontext()
        n.ui.value.return_value='changed'
        invoke=Mock()
        with self.assertRaisesRegex(RuntimeError,'draft_changed'):
            n.button(None,'fixture',{},invoke)
        invoke.assert_not_called()


if __name__ == '__main__': unittest.main()

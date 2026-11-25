# VoodooBox

A Channel Box style tree for inspecting and editing Maya nodes and deformer stacks. Children load lazily, so big scenes stay responsive.

```python
import sys; sys.path.append(r"D:/Users/Tyler/Documents/src/VoodooBox/scripts")
import voodooBox
voodooBox.show()                                     # docked as a tab beside the Channel Box
voodooBox.show(tabToChannelBox=False, floating=True)  # floating window
```

Maya 2025+ uses PySide6; older versions fall back to PySide2.

## The tree

- **Roots** are any nodes. Transforms list their shapes, and shapes list their deformer chain. By default the first deformer applied is on top; you can switch to Maya's Inputs order in Settings.
- **Input children**: nodes connected into the attributes listed in `inputChildren.json` appear as children. blendFalloff inputs appear under the blendFalloff, and falloffs plugged into any deformer's `weightFunction` appear under that deformer. Nesting and cycles are handled.
- **Attributes**: each node type has a list of default attributes. The first time VoodooBox sees a type, it builds that list from the type's Channel Box flags and writes it to `attributeVisibility.json`. **All** shows every attribute; the extra ones are dimmed. Compounds and existing array elements expand.
- **Lazy limits**: expanding an item creates at most `fetchBatch` children (500) or spends at most `fetchTimeout` seconds (0.5) on it. Past either limit, a ⚠ row appears: double-click it for the next batch, or Ctrl+double-click / right-click → Load All.

## Channels

- **Editing**: click a value and type. Relative edits work: `+=`, `-=`, `*=` and `/=`. So does arithmetic, for example `1/3`. Bools take `on` or `off`, and enums open a combo box. When several channels are selected, the edit applies to all of them. Every edit is one undo step.
- **Middle-drag**: middle-drag over a channel to drag the selected numeric channels. Ctrl is faster and Shift is slower, and a whole drag is one undo step. Speed is set under Settings → Slider Speed.
- **Colors**: keyed, driven, expression, constrained/pairBlend, connected, muted, anim layer and locked channels each get their own color. The colors are approximations of Maya's; edit them in `settings.json` → `colors`.
- **Connections**: if an input comes in through its default plug, only the source node is shown (`pSphereShape2`). Any other source shows as `node.plug`. The **Src** toggle shows sources instead of values on connected numeric channels.
- **Right-click menu**: this follows the Channel Box menu:
  - Key, Breakdown, Mute and Unmute
  - Cut, Copy, Paste and Delete keys
  - Break Connections and Select Connection
  - Lock, Unlock, Hide, Lock and Hide, Nonkeyable and Keyable
  - Expressions..., Set Driven Key... and Delete Attribute
  - Settings for names, slider speed and precision

  A VoodooBox submenu adds Quick Connect, "Make This Connection the Default", "Show/Hide by Default for This Node Type" and Copy Plug Path.

## Selection

Name cells use three highlight colors:

- **blue**: selected in the tree only
- **amber**: selected in Maya only
- **teal**: selected in both

Toolbar:

| Button | Does |
|---|---|
| Load / Add | Replace the tree with the Maya selection, or append it |
| Remove / Clear | Remove the selected roots, or empty the tree |
| Auto | Follow the Maya selection |
| Sync | Tree selection selects the nodes in Maya, and tries to select the channels in the main Channel Box so viewport middle-drag works (off by default) |
| All / Src | Show all attributes / show connection sources |
| Collapse / Refresh | Collapse everything / rebuild from the scene |
| ☰ | Settings, open the config folder, edit the JSON files, reload them |

The filter box matches attribute long and short names, and blendShape target aliases.

## Quick connect

Highlight an input channel, select the source object(s) in Maya, and press **Ctrl+Shift+C**. You can change the hotkey in Settings.

- The source's default plug is connected according to `defaultConnections.json`. If the rule wants a mesh and you selected a transform, its shape is used.
- On an array (`blendFalloff.target`, `cluster.weightFunction`), each selected object fills the next free element.
- The hotkey is an application-wide Qt shortcut and only fires while the VoodooBox panel exists and is visible. To use it from anywhere, bind the `VoodooBoxQuickConnect` runtime command in the Hotkey Editor (Custom Scripts → VoodooBox).

## Config files

They live in `<maya prefs>/voodooBox/`, or in `$VOODOOBOX_PREFS` if that is set.

| File | Contents |
|---|---|
| `settings.json` | Toggles, hotkey, limits, colors |
| `attributeVisibility.json` | `{"transform": ["translateX", ...]}`. A listed compound shows all its children. |
| `defaultConnections.json` | `{"cluster": {"matrix": {"sourceNodeType": "transform", "defaultPlug": "worldMatrix"}}}`. `sourceNodeType` can be a string, a list, or left out (any node). |
| `inputChildren.json` | `{"blendFalloff": ["weightFunction"]}`. Connections at or below these attributes become child nodes. |

Node type keys match through inheritance, so `geometryFilter` covers every deformer. Your files are merged over the copies shipped in `scripts/voodooBox/data`. Attributes that have a default-connection rule are always shown, since they are quick-connect targets.

## Tests

```
"C:/Program Files/Autodesk/Maya2026/bin/mayapy.exe" tests/run_tests.py
```

The tests build a scene in mayapy: a sphere with a blendShape and a cluster, plus a blendFalloff with primitive falloffs. They run Qt's `QAbstractItemModelTester` over the model and check the tree shape, display formatting, edits and undo, drag, states, quick connect, callbacks (connection, delete, rename, new scene), lazy limits, filters, selection sync and cleanup.

## Notes

- Maya's own virtual slider can't be attached to a custom Qt widget. Middle-drag inside the tree therefore uses `dragFilter.py`. The viewport middle-drag only works through Sync mirroring the selection into the main Channel Box.
- `dragFilter.py` is adapted from the Stacker/Simplex copy. That copy tested `if self._dragType:`, which is always true for an Enum member. As a result, `dragPressed` fired on every mouse move before the drag threshold was crossed.

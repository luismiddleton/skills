-- workflow-template.lua
-- Reusable atomic Rex window blueprint executed via:
--   rex do -s <session_id> workflow-template.lua \
--     name=Workspace cwd=/abs/path/to/repo cmd="npm run dev" ratio=0.65 --json
--
-- Creates a 3-pane workflow tab atomically:
--   Left  (ratio):       primary workspace shell ("work")
--   Right-top (0.6):     companion command / dev server ("runner")
--   Right-bottom (0.4):  verification / logs shell ("verify")
--
-- Note: On remote `-S` hosts, a missing `cwd` silently falls back to `$HOME`.
-- Returns JSON: { session_id, window_id, block_ids, labels }

local shell = "com.superlogical.terminal.shell"

local name = rex.args.name or "Workspace"
local cwd = rex.args.cwd or ""
local cmd = rex.args.cmd or ""
local ratio = tonumber(rex.args.ratio) or 0.65
local focus = rex.args.focus
if focus == nil then focus = true end

if ratio <= 0.1 or ratio >= 0.9 then
  error("ratio must be between 0.1 and 0.9", 0)
end

local function make_options(initial_cmd)
  local opts = {}
  if cwd ~= "" then
    opts.cwd = cwd
  end
  if initial_cmd ~= nil and initial_cmd ~= "" then
    -- Run inside an interactive shell so Ctrl-C returns to a usable prompt.
    opts.initial_input = initial_cmd .. "\n"
  end
  return opts
end

local layout = rex.layout.horizontal(
  ratio,
  rex.layout.block{
    flavor  = shell,
    label   = "work",
    options = make_options(nil),
  },
  rex.layout.vertical(
    0.6,
    rex.layout.block{
      flavor  = shell,
      label   = "runner",
      options = make_options(cmd),
    },
    rex.layout.block{
      flavor  = shell,
      label   = "verify",
      options = make_options(nil),
    }
  )
)

local res, err = rex.session.new_window{
  window_label = name,
  focus        = focus,
  layout       = layout,
}
if err ~= nil then
  error("failed to create workflow window: " .. tostring(err), 0)
end

return {
  session_id = rex.session_id,
  window_id  = res.window_id,
  block_ids  = res.block_ids,
  labels     = { "work", "runner", "verify" },
}

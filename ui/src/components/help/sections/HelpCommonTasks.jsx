import { PRODUCT_NAME } from '../../../utils/productName';
export function HelpCommonTasks({ onNavigate }) {
  const tasks = [
    {
      title: 'Run a large language model',
      desc: 'Activate the GPU loadout for your model size; its vLLM server starts with it. The model can need a few more minutes to load after the switching banner has gone before it answers.',
      section: 'loadout',
      tags: [{ label: '/#/loadout', color: 'cyan' }],
    },
    {
      title: 'Fine-tune a model with my own data',
      desc: 'Copy train.jsonl to the workstation, stop the active loadout and activate training-lora-text, which starts the run. The Training page cannot start jobs yet.',
      section: 'training',
      tags: [{ label: '/#/training', color: 'purple' }],
    },
    {
      title: 'Train an image LoRA (Stable Diffusion)',
      desc: 'Stop the active loadout, activate training-lora-image and run Kohya on your image dataset. The Training page cannot start jobs yet.',
      section: 'training',
      tags: [{ label: '/#/training', color: 'purple' }],
    },
    {
      title: `Connect an AI client to ${PRODUCT_NAME}`,
      desc: 'Copy the LAN base URL (https://ai.local/v1) and paste it into your client (e.g. Cursor, Open WebUI), with LLM_PROXY_LAN_API_KEY as the API key.',
      section: 'expose',
      tags: [{ label: '/#/expose', color: 'green' }],
    },
    {
      title: `Use ${PRODUCT_NAME} as an MCP server`,
      desc: 'Start an MCP server and export the config of the running servers for claude_desktop_config.json.',
      section: 'expose',
      tags: [{ label: '/#/expose', color: 'green' }],
    },
    {
      title: 'Generate an API key',
      desc: 'Create a named API key for programmatic access. The key is shown once — copy it before dismissing.',
      section: 'expose',
      tags: [{ label: '/#/expose', color: 'green' }],
    },
    {
      title: 'Add a training dataset',
      desc: 'On the workstation, copy text data to /data/datasets/text/formatted/train.jsonl, or images and captions to /data/datasets/images/tagged/10_myconcept/.',
      section: 'resources',
      tags: [{ label: '/#/resources', color: 'amber' }],
    },
    {
      title: 'Run a ComfyUI image generation session',
      desc: 'Activate the image-studio loadout, which starts ComfyUI, then open it with Open ↗ on its Tools card.',
      section: 'loadout',
      tags: [{ label: '/#/loadout', color: 'cyan' }, { label: '/#/tools', color: 'cyan' }],
    },
    {
      title: 'View GPU usage and temperatures',
      desc: 'Monitor real-time per-GPU metrics: temperature, VRAM, power draw and utilization, with their history.',
      section: 'monitor',
      tags: [{ label: '/#/monitor', color: 'amber' }],
    },
    {
      title: 'Check why a service is not working',
      desc: 'Check the service status under Operations → Services and read its log under Monitor → Logs. Operations → Diagnostics checks the GPUs, Docker and disk space.',
      section: 'operations',
      tags: [{ label: '/#/operations', color: 'amber' }],
    },
    {
      title: 'Restart a stuck service',
      desc: 'Go to Operations → Services and click the restart button for the affected service.',
      section: 'operations',
      tags: [{ label: '/#/operations', color: 'amber' }],
    },
    {
      title: 'Add a new user to the system',
      desc: 'Create a user account with + Create User under Admin → Users; the account is made in Authentik.',
      section: 'admin',
      tags: [{ label: '/#/admin/users', color: 'purple' }],
    },
    {
      title: 'Back up my configuration',
      desc: 'Run a backup of volumes, service data, databases and configs with Run Backup Now under Settings → Backups.',
      section: 'settings',
      tags: [{ label: '/#/settings', color: 'green' }],
    },
    {
      title: 'Use voice transcription (speech-to-text)',
      desc: 'Activate a loadout that includes Whisper (inference-4gpu, inference-4gpu-large or a Huihui loadout), then record audio from your browser microphone.',
      section: 'voice',
      tags: [{ label: '/#/voice', color: 'purple' }],
    },
  ];

  const tagColorMap = { cyan: 'help-tag-cyan', purple: 'help-tag-purple', amber: 'help-tag-amber', green: 'help-tag-green' };

  return (
    <div className="help-section">
      <div className="help-section-header">
        <h2 className="help-section-title">Common Tasks</h2>
        <p className="help-section-subtitle">
          Quick links to the most common workflows on {PRODUCT_NAME}. Click a card to jump to the relevant documentation section.
        </p>
      </div>

      <div className="help-tasks-grid">
        {tasks.map((task) => (
          <div
            key={task.title}
            className="help-task-card"
            onClick={() => onNavigate(task.section)}
            role="button"
            tabIndex={0}
            onKeyDown={(e) => {
              // A button acts on Enter and on Space; Space must not scroll the page.
              if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                onNavigate(task.section);
              }
            }}
          >
            <div className="help-task-card-title">
              <span>{task.title}</span>
              <span className="help-task-card-arrow">›</span>
            </div>
            <div className="help-task-card-desc">{task.desc}</div>
            <div className="help-task-card-tags">
              {task.tags.map((t) => (
                <span key={t.label} className={`help-tag ${tagColorMap[t.color]}`}>
                  {t.label}
                </span>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

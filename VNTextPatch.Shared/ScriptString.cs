namespace VNTextPatch.Shared
{
    public struct ScriptString
    {
        public ScriptString(string text, ScriptStringType type, string chapter = null)
        {
            Text = text;
            Type = type;
            Chapter = chapter;
        }

        public string Text;
        public ScriptStringType Type;
        public string Chapter;

        public override string ToString()
        {
            return Text;
        }
    }
}

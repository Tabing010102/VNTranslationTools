using NPOI.OpenXmlFormats.Dml.Diagram;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using VNTextPatch.Shared.Util;

namespace VNTextPatch.Shared.Scripts.Softpal
{
    public class SoftpalScript : IScript
    {
        private byte[] _code;
        private byte[] _text;
        private readonly List<TextOperand> _textOperands = new List<TextOperand>();
        private readonly List<ChapterMarker> _chapterMarkers = new List<ChapterMarker>();

        public string Extension => ".src";

        private bool replaceScriptSrcConstant(string name, int originalVal, int replacementVal, int expectedOffset)
        {
            if (_code[expectedOffset] == (originalVal & 0xFF) && _code[expectedOffset + 1] == (originalVal >> 8))
            {
                _code[expectedOffset] = (byte)(replacementVal & 0xFF);
                _code[expectedOffset + 1] = (byte)(replacementVal >> 8);
                if (RuntimeConfig.DebugLogging) Console.WriteLine($"Replaced script.src value at 0x{expectedOffset:X} ({name}) from {originalVal} to {replacementVal}");
                return true;
            }
            int actualVal = _code[expectedOffset] | (_code[expectedOffset + 1] << 8);
            Console.WriteLine($"\u001b[93mWarning: Failed to replace script.src value at 0x{expectedOffset:X} ({name}):\u001b[0m expected {originalVal}, found {actualVal}");
            return false;
        }
        private void expandMaxLineLength()
        {
            int originalVal = SharedConstants.GAME_DEFAULT_MAX_LINE_WIDTH;
            // screen width is around 610, textbox boundary around 570.
            // Note that raising this also slows down text fade-in across lines
            int replacementVal = RuntimeConfig.MaxLineWidth;

            int expectedOffset = 0x26084;

            replaceScriptSrcConstant("maxLineWidth", originalVal, replacementVal, expectedOffset);
        }

        private void expandSpacingBetweenLines()
        {
            int originalVal = SharedConstants.GAME_DEFAULT_SPACING_BETWEEN_LINES;
            int replacementVal = RuntimeConfig.FontYSpacingBetweenLines;
            int expectedOffset = 0x2605C;

            replaceScriptSrcConstant("fontYSpacingBetweenLines", originalVal, replacementVal, expectedOffset);
        }

        public void Load(ScriptLocation location)
        {
            string codeFilePath = location.ToFilePath();
            _code = File.ReadAllBytes(codeFilePath);

            string folderPath = Path.GetDirectoryName(codeFilePath);
            string textFilePath = Path.Combine(folderPath, "TEXT.DAT");
            if (!File.Exists(textFilePath))
                throw new FileNotFoundException($"TEXT.DAT not found at {textFilePath}");

            string pointFilePath = Path.Combine(folderPath, "POINT.DAT");
            if (!File.Exists(pointFilePath))
                throw new FileNotFoundException($"POINT.DAT not found at {pointFilePath}");

            _text = File.ReadAllBytes(textFilePath);
            _text[0] = (byte)'_';       // Explicitly mark as not encrypted
            List<int> labelOffsets = ReadPointDat(pointFilePath);

            _textOperands.Clear();
            _chapterMarkers.Clear();
            using MemoryStream codeStream = new MemoryStream(_code);
            using StreamWriter writer = GetDisassemblyWriter(codeFilePath);
            SoftpalDisassembler disassembler = new SoftpalDisassembler(codeStream, labelOffsets, writer);
            disassembler.TextAddressEncountered += (offset, type) => _textOperands.Add(new TextOperand(offset, type));
            disassembler.ScenarioTitleEncountered += offset => _chapterMarkers.Add(new ChapterMarker(_textOperands.Count, offset));
            disassembler.Disassemble();
        }

        public IEnumerable<ScriptString> GetStrings()
        {
            MemoryStream textStream = new MemoryStream(_text);
            BinaryReader textReader = new BinaryReader(textStream);
            string currentChapter = null;
            int markerIndex = 0;

            for (int i = 0; i < _textOperands.Count; i++)
            {
                while (markerIndex < _chapterMarkers.Count && _chapterMarkers[markerIndex].TextOperandIndex == i)
                {
                    currentChapter = ReadText(_chapterMarkers[markerIndex].CodeOffset, textStream, textReader);
                    markerIndex++;
                }

                TextOperand operand = _textOperands[i];

                if (operand.Type == ScriptStringType.LogCharacterName)
                {
                    // Skip if followed by split lines (redundant — can be reconstructed from split parts)
                    bool isSplit = i + 2 < _textOperands.Count
                        && _textOperands[i + 2].Type == ScriptStringType.SplitCharacterName;
                    if (isSplit)
                        continue;
                    // Otherwise extract (e.g. letters: substantive text not duplicated elsewhere)
                }
                else if (operand.Type == ScriptStringType.LogMessage)
                {
                    // Skip if followed by split lines (redundant — can be reconstructed from split parts).
                    // The next operand may be SplitCharacterName or SplitMessage (when name.Value < 0).
                    ScriptStringType? nextType = i + 1 < _textOperands.Count ? _textOperands[i + 1].Type : (ScriptStringType?)null;
                    bool isSplit = nextType == ScriptStringType.SplitCharacterName || nextType == ScriptStringType.SplitMessage;
                    if (isSplit)
                        continue;
                    // Otherwise extract (e.g. letters or loose LogMessages)
                }

                string text = ReadText(operand.Offset, textStream, textReader);

                // Map split and log types to base types for compatibility
                ScriptStringType yieldType = operand.Type;
                if (yieldType == ScriptStringType.SplitCharacterName || yieldType == ScriptStringType.LogCharacterName)
                    yieldType = ScriptStringType.CharacterName;
                else if (yieldType == ScriptStringType.SplitMessage || yieldType == ScriptStringType.LogMessage)
                    yieldType = ScriptStringType.Message;

                yield return new ScriptString(text, yieldType, currentChapter);
            }
        }

        private string ReadText(int codeOffset, Stream textStream, BinaryReader textReader)
        {
            int addr = BitConverter.ToInt32(_code, codeOffset);
            textStream.Position = addr + 4;
            return textReader.ReadZeroTerminatedSjisString();
        }

        private static Regex controlCodeRegex = new Regex(@"<([^>]+)>");
        private static Regex sizeCodeRegex = new Regex(@"^<s(\d+)>");

        private string SoftpalizeText(string text, Boolean warningsEnabled = true)
        {
            bool noWrap = false;
            if (text.StartsWith("<noWrap>") || text.StartsWith("<nowrap>"))
            {
                noWrap = true;
                text = text.Substring(8, text.Length - 8);
            }

            // Check for monospace mode
            bool monospace = text.StartsWith("<monospace>");

            // Parse <sN> size prefix
            string sizePrefix = "";
            int fontSize = 0;
            Match sizeMatch = sizeCodeRegex.Match(text);
            if (sizeMatch.Success)
            {
                sizePrefix = sizeMatch.Value;
                fontSize = int.Parse(sizeMatch.Groups[1].Value);
                text = text.Substring(sizeMatch.Length);
            }

            // Skip fancy quotes and em dash replacement in monospace mode
            if (!monospace)
            {
                text = StringUtil.FancifyQuotes(text);

                if (warningsEnabled && text.Count(c => c == '\u201c') != text.Count(c => c == '\u201d'))
                {
                    Console.WriteLine("\u001b[93mWarning: unmatched double-quote in\u001b[0m " +
                        text.Replace("\u201c", "\u001b[93m\u201c\u001b[0m").Replace("\u201d", "\u001b[93m\u201d\u001b[0m"));
                }

                text = text.Replace("--", "―"); // em dash replacement
            }
            // Fix accidental copy-pastes of similar-looking Japanese characters into English
            text = text.Replace("＆", "&"); // 0xff06 (fullwidth ampersand) is intended to be ASCII ampersand
            text = text.Replace("—", "―");  // 0x8213 (horizontal bar) is intended to be em-dash 0x8212

            text = text.Replace("%0", $@"{SharedConstants.MAP_UNICODE_8}"); // Softpal's heart symbol pseudo-control code is complicated to support so just replace it with a Unicode heart
            text = text.Replace("…", "..."); // ellipsis replacement

            text = text.Replace("\r\n", "<br>");
            text = text.Replace("\n", "<br>");
            if (!noWrap)
            {
                WordWrapper wrapper;
                if (monospace && ProportionalWordWrapper.Monospace != null)
                    wrapper = ProportionalWordWrapper.Monospace;
                else if (fontSize > 0)
                    wrapper = ProportionalWordWrapper.GetForSize(fontSize + RuntimeConfig.FontHeightIncrease);
                else
                    wrapper = ProportionalWordWrapper.Default;
                text = wrapper.Wrap(text, controlCodeRegex, "<br>");
            }

            // Prepend the size prefix back to the result
            text = sizePrefix + text;

            // Remap characters that don't plumb correctly in SoftPal to half-width katakana
            // (they will be mapped back in VNTextProxy)
            text = text.Replace(SharedConstants.MAP_UNICODE_2, SharedConstants.MAP_SJIS_2);
            text = text.Replace(SharedConstants.MAP_UNICODE_3, SharedConstants.MAP_SJIS_3);
            text = text.Replace(SharedConstants.MAP_UNICODE_4, SharedConstants.MAP_SJIS_4);
            text = text.Replace(SharedConstants.MAP_UNICODE_5, SharedConstants.MAP_SJIS_5);
            text = text.Replace(SharedConstants.MAP_UNICODE_6, SharedConstants.MAP_SJIS_6);
            text = text.Replace(SharedConstants.MAP_UNICODE_7, SharedConstants.MAP_SJIS_7);
            text = text.Replace(SharedConstants.MAP_UNICODE_8, SharedConstants.MAP_SJIS_8);

            text = text.Replace(' ', SharedConstants.MAP_SPACE_CHARACTER);

            // Replace percentage symbol only if it's not used as a control code
            // %0: Heart emoji, %1: multiple sweat drops (stressed) emoji, %2: single sweat drop (awkward) emoji, %3: forehead-vein-popping (anger) emoji
            text = Regex.Replace(text, $@"{SharedConstants.MAP_UNICODE_1}(?![0123])", SharedConstants.MAP_SJIS_1.ToString());

            // Truncate to 250 characters to prevent buffer overflow
            if (text.Length > 250)
            {
                if (warningsEnabled)
                {
                    Console.WriteLine("\u001b[93mWarning: more than 250 characters in:\u001b[0m " + text);
                }
                text = text.Substring(0, 250);
            }

            return text;
        }

        public void WritePatched(IEnumerable<ScriptString> strings, ScriptLocation location)
        {
            expandMaxLineLength();
            expandSpacingBetweenLines();

            string codeFilePath = location.ToFilePath();
            using Stream codeStream = File.Open(codeFilePath, FileMode.Create, FileAccess.Write);
            BinaryWriter codeWriter = new BinaryWriter(codeStream);
            codeWriter.Write(_code);

            string textFilePath = Path.Combine(Path.GetDirectoryName(codeFilePath), "TEXT.DAT");
            using Stream textStream = File.Open(textFilePath, FileMode.Create, FileAccess.Write);
            BinaryWriter textWriter = new BinaryWriter(textStream);
            textWriter.Write(_text);

            void WriteAndPatch(string s, int patchOffset)
            {
                int newAddr = (int)textStream.Length;
                textWriter.Write(0);
                textWriter.WriteZeroTerminatedSjisString(s);

                codeStream.Position = patchOffset;
                codeWriter.Write(newAddr);
            }

            int iteration = 0;
            List<string> stringStack = new List<string>();
            using IEnumerator<ScriptString> stringEnumerator = strings.GetEnumerator();
            for (int operandIdx = 0; operandIdx < _textOperands.Count; operandIdx++)
            {
                TextOperand operand = _textOperands[operandIdx];
                iteration++;

                // The split pattern blocks below preprocess several related strings as a group and then push
                // the result on the stringStack. So if the stringStack is nonempty, just insert what's in it
                // and continue until it's empty.
                if (stringStack.Count > 0)
                {
                    string str = stringStack[0];
                    WriteAndPatch(str, operand.Offset);
                    stringStack.RemoveAt(0);
                    continue;
                }

                // Verify that the operands following operandIdx match the expected split pattern.
                void verifySplitPattern(int startIdx, ScriptStringType[] expectedTypes)
                {
                    for (int j = 0; j < expectedTypes.Length; j++)
                    {
                        int idx = startIdx + j;
                        ScriptStringType actual = idx < _textOperands.Count ? _textOperands[idx].Type : ScriptStringType.Internal;
                        if (actual != expectedTypes[j])
                            throw RedError(
                                $"Unexpected split pattern at operand offset 0x{operand.Offset:X}: " +
                                $"operand[+{idx - operandIdx}] expected {expectedTypes[j]}, got {actual}");
                    }
                }

                string nextString(ScriptStringType expectedType)
                {
                    if (!stringEnumerator.MoveNext())
                        throw RedError("Not enough lines in translation");
                    if (stringEnumerator.Current.Type != expectedType)
                        throw RedError(
                            $"String type mismatch at iteration #{iteration} " +
                            $"(operand offset 0x{operand.Offset:X}): expected {expectedType}, " +
                            $"got {stringEnumerator.Current.Type}, text={stringEnumerator.Current.Text}");
                    return stringEnumerator.Current.Text;
                }

                // Reconstitute a split message's LogMessage from its two halves.
                // Concatenates, applies SoftpalizeText, then re-splits at the formatted boundary.
                (string logString, string msg1, string msg2) reconstituteSplitMessage(string rawMsg1, string rawMsg2)
                {
                    string log = SoftpalizeText(rawMsg1 + rawMsg2);
                    string fmtMsg1 = SoftpalizeText(rawMsg1, warningsEnabled: false);

                    int cutpoint = fmtMsg1.Length;
                    // Final space may be converted to '<br>' so move the cutpoint back 1 to avoid splitting the control code
                    if (fmtMsg1[cutpoint - 1] == '|') { cutpoint--; }

                    return (log, log.Substring(0, cutpoint), log.Substring(cutpoint));
                }

                // LogCharacterName + LogMessage come from the log instruction (syscall 0x20014).
                // For split messages, these are followed by SplitCharacterName/SplitMessage operands.
                // We detect the split case by peeking ahead at operand[i+2].
                //
                // Ingame, a split message appears as a normal-looking textbox with the first half
                // appearing more slowly than the second.
                if (operand.Type == ScriptStringType.LogCharacterName)
                {
                    ScriptStringType? nextType = operandIdx + 2 < _textOperands.Count
                        ? _textOperands[operandIdx + 2].Type : (ScriptStringType?)null;

                    if (nextType == ScriptStringType.SplitCharacterName)
                    {
                        // Sanity-check the full 6-operand pattern:
                        //   LogCharacterName, LogMessage, SplitCharacterName, SplitMessage, SplitCharacterName, SplitMessage
                        verifySplitPattern(operandIdx + 1, new[] {
                            ScriptStringType.LogMessage, ScriptStringType.SplitCharacterName,
                            ScriptStringType.SplitMessage, ScriptStringType.SplitCharacterName,
                            ScriptStringType.SplitMessage
                        });

                        // In the extraction, because we don't extract logs for splits to avoid redundancy,
                        // we expect only 4 strings instead of 6: name1, msg1, name2, msg2.
                        string name1 = SoftpalizeText(nextString(ScriptStringType.CharacterName));
                        string rawMsg1 = nextString(ScriptStringType.Message);
                        string name2 = SoftpalizeText(nextString(ScriptStringType.CharacterName));
                        string rawMsg2 = nextString(ScriptStringType.Message);

                        if (name1 != name2)
                            throw RedError(
                                $"Split message name mismatch at operand offset 0x{operand.Offset:X}: \"{name1}\" != \"{name2}\"");

                        var (logString, message1, message2) = reconstituteSplitMessage(rawMsg1, rawMsg2);

                        WriteAndPatch(name1, operand.Offset);
                        stringStack.Add(logString);
                        stringStack.Add(name1);
                        stringStack.Add(message1);
                        stringStack.Add(name2);
                        stringStack.Add(message2);
                        continue;
                    }
                }

                // Nameless (narration) LogMessage
                if (operand.Type == ScriptStringType.LogMessage)
                {
                    ScriptStringType? nextType = operandIdx + 1 < _textOperands.Count
                        ? _textOperands[operandIdx + 1].Type : (ScriptStringType?)null;

                    if (nextType == ScriptStringType.SplitMessage)
                    {
                        // Sanity-check the pattern: LogMessage, SplitMessage, SplitMessage
                        verifySplitPattern(operandIdx + 1, new[] {
                            ScriptStringType.SplitMessage, ScriptStringType.SplitMessage
                        });

                        string rawMsg1 = nextString(ScriptStringType.Message);
                        string rawMsg2 = nextString(ScriptStringType.Message);

                        var (logString, message1, message2) = reconstituteSplitMessage(rawMsg1, rawMsg2);

                        WriteAndPatch(logString, operand.Offset);
                        stringStack.Add(message1);
                        stringStack.Add(message2);
                        continue;
                    }
                }

                // Insertion of normal messages one at a time.
                // Loose log-only messages (usually, voiced text that's hardcoded into images) are
                // extracted as their base types (LogCharacterName->CharacterName, LogMessage->Message)
                ScriptStringType expectedType = operand.Type;
                if (expectedType == ScriptStringType.LogCharacterName)
                    expectedType = ScriptStringType.CharacterName;
                else if (expectedType == ScriptStringType.LogMessage)
                    expectedType = ScriptStringType.Message;

                string text = SoftpalizeText(nextString(expectedType));

                WriteAndPatch(text, operand.Offset);
            }

            if (stringEnumerator.MoveNext())
                throw RedError($"Too many lines in translation (next unmatched: type={stringEnumerator.Current.Type}, text={stringEnumerator.Current.Text})");

            Console.WriteLine($"Inserted script successfully. Processed {_textOperands.Count} operands, {iteration} iterations. TEXT.DAT size: {textStream.Length} bytes.");
        }

        private static List<int> ReadPointDat(string filePath)
        {
            using Stream stream = File.OpenRead(filePath);
            BinaryReader reader = new BinaryReader(stream);

            string magic = Encoding.ASCII.GetString(reader.ReadBytes(0x10));
            if (magic != "$POINT_LIST_****")
                throw RedError("Failed to read POINT.DAT: invalid magic");

            List<int> labelOffsets = new List<int>();
            while (stream.Position < stream.Length)
            {
                labelOffsets.Add(SoftpalDisassembler.CodeOffset + reader.ReadInt32());
            }
            labelOffsets.Reverse();
            return labelOffsets;
        }

        private static InvalidDataException RedError(string message)
        {
            return new InvalidDataException("\u001b[91m" + message + "\u001b[0m");
        }

        private static StreamWriter GetDisassemblyWriter(string codeFilePath)
        {
            return null;
            /*
            Stream stream = File.Open(Path.ChangeExtension(codeFilePath, ".txt"), FileMode.Create, FileAccess.Write);
            return new StreamWriter(stream);
            */
        }

        private readonly struct TextOperand
        {
            public TextOperand(int offset, ScriptStringType type)
            {
                Offset = offset;
                Type = type;
            }

            public readonly int Offset;
            public readonly ScriptStringType Type;
        }

        private readonly struct ChapterMarker
        {
            public ChapterMarker(int textOperandIndex, int codeOffset)
            {
                TextOperandIndex = textOperandIndex;
                CodeOffset = codeOffset;
            }

            public readonly int TextOperandIndex;
            public readonly int CodeOffset;
        }
    }
}
